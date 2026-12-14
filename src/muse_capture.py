#!/usr/bin/env python3
"""
MUSE//CONTROL - modulo di cattura schermo (solo nuovo modulo, nessuna
integrazione automatica in agent.py).

Obiettivo: la migliore cattura Windows realisticamente ottenibile senza
dipendenze native aggiuntive, con fallback onesto e mai un crash dell'agente.

Motori, in ordine di preferenza su Windows:
  1. DXGI Desktop Duplication via ctypes/COM (IDXGIOutputDuplication).
     Vede il desktop composto da DWM: finestre layered, overlay, la maggior
     parte dei fullscreen borderless e molti fullscreen esclusivi recenti.
     Non vede contenuti protetti (DRM/HDCP: vengono mascherati, il flag
     ``protected_content_masked`` lo dichiara) ne' il desktop sicuro UAC.
  2. GDI BitBlt con SRCCOPY|CAPTUREBLT via ctypes (niente PowerShell):
     stesso comportamento provato del percorso attuale di agent.py, con
     cursore hardware disegnato da DrawIconEx dentro il frame.
Windows Graphics Capture (WGC) NON e' implementata: viene solo rilevata la
presenza del tipo WinRT e ``wgc_active`` resta sempre False. Dichiarare il
contrario sarebbe falso.

Isolamento: CaptureService esegue la cattura in un processo worker Python
persistente (``muse_capture.py --worker``) che parla JSON su stdin/stdout.
Se il worker si blocca (driver/DXGI) scade un timeout, il worker viene
ucciso e riavviato e la richiesta viene ritentata una volta forzando il
motore GDI; se anche quello fallisce si prova un processo one-shot, poi si
solleva CaptureError. Un hang o un access violation DXGI non puo' quindi
bloccare l'agente. Dopo ``dxgi_crash_limit`` crash/hang consecutivi del
worker durante un tentativo DXGI/auto si apre un circuit breaker: le
richieste auto (e DXGI con fallback) vengono forzate a GDI in modo stabile
e dichiarato (``dxgi_circuit_open`` in info/capabilities/status), invece di
riprovare DXGI e crashare a ogni frame. Dopo il cooldown (default 60s) una
prova half-open ritenta DXGI una volta; ``reset_dxgi_circuit()`` lo richiude
subito. Desktop statico != cache stantia: Desktop Duplication consegna
un frame solo al cambiamento e segnala ACCESS_LOST se la duplicazione
muore, quindi un timeout di acquisizione con cache presente prova che
il contenuto non e' cambiato. Oltre ``MAX_DXGI_CACHE_AGE_S`` (3 s) la
cache viene riverificata a ogni serve (il timeout stesso e' la prova:
duplicazione viva, nessun cambiamento) e servita dichiarata
(``content_static``/``cache_revalidated``/``frame_freshness`` =
``static_verified`` con ``freshness_evidence``, eta' vera in
``frame_age_ms``: statico verificato != stale), senza degradare
a GDI a ogni frame e senza buttare la sessione DXGI (batteria v32:
fallback GDI permanente dopo 3,1 s di schermo fermo).
``timeout_s`` del servizio e' la deadline totale della richiesta, divisa
tra i tentativi, e ogni richiesta porta un ``request_id`` riecheggiato
dal worker.

Vincoli rispettati per costruzione:
  - nessun fotogramma scritto su disco: JPEG solo in memoria (base64 solo
    sulla pipe locale worker<->agente);
  - nessuna rete, nessuna porta, nessun socket;
  - crop di regione lato server, in coordinate virtual-screen assolute;
  - cursore incluso nel frame (DXGI: sprite composito in software;
    GDI: DrawIconEx), con flag onesto ``cursor_drawn``;
  - importabile su Linux senza crash: tutto il codice Windows e' dietro
    guardie ``sys.platform == "win32"`` e import pigri. Su Linux cattura
    solo via Pillow/X11 se DISPLAY e' presente, altrimenti dichiara
    indisponibilita' invece di inventare un frame.

API per l'integrazione (il coordinatore la collega in agent.py):

    from muse_capture import CaptureService, Region

    capture = CaptureService()          # worker pigro, parte alla 1a richiesta
    jpeg_bytes, info = capture.capture(monitor="1")            # come oggi
    jpeg_bytes, info = capture.capture(
        monitor="2", region=Region(x=100, y=50, width=800, height=600),
        max_width=1600, quality=72, include_cursor=True)
    caps = capture.capabilities()       # dict onesto, vedi sotto
    capture.close()                     # allo shutdown dell'agente

``info`` e' compatibile con le chiavi gia' usate da agent.py (width, height,
left, top, monitor, device_name, primary, monitors, capture_engine,
capture_mode, cursor_drawn) e aggiunge: output_width/output_height (pixel
JPEG reali), scale, region_applied, frame_cached/frame_age_ms (DXGI riusa
l'ultimo frame se il desktop e' fermo), protected_content_masked,
fallback_errors, encoder, elapsed_ms. ``left``/``top``/``width``/``height``
descrivono sempre la porzione di desktop mostrata (dopo il crop), quindi la
mappatura clic esistente resta corretta anche con il crop attivo.

Limiti dichiarati: il percorso DXGI/COM e' scritto secondo le interfacce
documentate Microsoft ma NON e' stato provato su Windows in questo ambiente
Linux; per questo ogni suo fallimento degrada a GDI invece di rompere lo
stream, e ``dxgi_active`` diventa True solo dopo un frame DXGI riuscito.
Rotazioni monitor 90/270 e formati HDR (R10G10B10A2) degradano a GDI.
"""

from __future__ import annotations

import base64
import ctypes
import hashlib
import io
import json
import os
import struct
import subprocess
import sys
import threading
from collections import OrderedDict, deque
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable, Optional, Sequence

from muse_win32_types import GUID as _GUID, POINT as _POINT, RECT as _RECT

__all__ = [
    "CaptureError",
    "DxgiError",
    "CaptureTimeout",
    "CaptureUnavailable",
    "CaptureRequest",
    "CaptureResult",
    "CaptureService",
    "CursorSprite",
    "MonitorInfo",
    "RawFrame",
    "Region",
    "capture_capabilities",
    "capture_once",
    "composite_cursor",
    "crop_bgra",
    "engine_order",
    "format_hresult",
    "hresult_name",
    "unpack_mapped_rows",
    "handle_request",
    "list_monitors",
    "normalize_monitor", "MOSAIC_ALIASES",
    "parse_region",
    "scaled_dimensions",
    "stitch_bgra",
    "engine_label", "FrameMetrics", "MAX_DXGI_CACHE_AGE_S",
    "frame_freshness",
]

IS_WINDOWS = sys.platform == "win32"

ENGINE_DXGI = "dxgi-desktop-duplication"
ENGINE_GDI = "gdi-captureblt"
ENGINE_LINUX = "linux-pillow-x11"
ENGINE_AUTO = "auto"

DEFAULT_MAX_WIDTH = 1600
DEFAULT_JPEG_QUALITY = 72
DEFAULT_ACQUIRE_TIMEOUT_MS = 60
DEFAULT_SERVICE_TIMEOUT_S = 5.0
# Intervallo di riverifica della cache DXGI su desktop statico: oltre
# questa eta' il timeout di AcquireNextFrame (nessun cambiamento, e
# ACCESS_LOST se la duplicazione muore) riverifica il contenuto, che
# viene servito dichiarato statico con la sua eta' vera. NON e' un
# limite oltre cui degradare a GDI: quello rendeva il fallback
# permanente su qualunque schermo fermo da piu' di 3 secondi.
MAX_DXGI_CACHE_AGE_S = 3.0
MAX_FRAME_DIMENSION = 16384
MAX_FRAME_PIXELS = 100_000_000


def _child_env(extra=None):
    """Env figli interni: mai il token agente."""
    env = {k: v for k, v in os.environ.items()
           if k != "MUSE_CONTROL_AGENT_TOKEN"}
    env.update(extra or {})
    env.pop("MUSE_CONTROL_AGENT_TOKEN", None)
    return env


def engine_label(engine: Optional[str], fallback_used: bool = False) -> str:
    """Etichetta umana del motore, con fallback esplicito.

    La pagina non deve dedurre da ``capture_engine`` grezzo se sta
    vedendo DXGI o il ripiego GDI: ``GDI CaptureBlt (fallback)``.
    """
    labels = {
        ENGINE_DXGI: "DXGI Desktop Duplication",
        ENGINE_GDI: "GDI CaptureBlt",
        ENGINE_LINUX: "Linux Pillow/X11",
    }
    label = labels.get(str(engine or ""), str(engine or "sconosciuto"))
    if fallback_used and engine != ENGINE_DXGI:
        label += " (fallback)"
    return label


def frame_freshness(frame_cached: Any, frame_age_ms: Any,
                    content_static: Any = False,
                    cache_revalidated: Any = False,
                    cache_verified_age_ms: Any = None,
                    evidence: Any = None) -> dict[str, Any]:
    """Classifica freschezza con evidenza, mai dalla sola eta'.

    DXGI consegna un frame solo al cambiamento: un AcquireNextFrame in
    timeout (o un frame solo-puntatore) da una duplicazione viva prova
    che il desktop e' invariato (morta darebbe ACCESS_LOST). Quindi
    eta' 19.908 ms + ``content_static`` + riverifica recente =
    ``static_verified`` (contenuto corrente, non stale); la stessa
    eta' senza riverifica = ``stale_unverified``. Chi giudica (audit)
    deve usare ``content_stale``/``static_verified``, non l'eta' nuda.
    """
    age = (float(frame_age_ms)
           if isinstance(frame_age_ms, (int, float))
           and not isinstance(frame_age_ms, bool) else None)
    verified_age = (float(cache_verified_age_ms)
                    if isinstance(cache_verified_age_ms, (int, float))
                    and not isinstance(cache_verified_age_ms, bool)
                    else None)
    threshold_ms = MAX_DXGI_CACHE_AGE_S * 1000
    if not frame_cached:
        kind, stale, static_verified = "fresh", False, False
        default_evidence = "frame_acquisito_ora"
    elif age is not None and age <= threshold_ms:
        kind, stale, static_verified = "cached_recent", False, False
        default_evidence = "cache_dxgi_recente"
    elif (content_static and cache_revalidated
            and verified_age is not None
            and verified_age <= threshold_ms):
        kind, stale, static_verified = "static_verified", False, True
        default_evidence = "dxgi_riverifica_senza_cambiamento"
    else:
        kind, stale, static_verified = "stale_unverified", True, False
        default_evidence = "cache_vecchia_senza_riverifica_recente"
    return {
        "frame_freshness": kind,
        "content_stale": stale,
        "static_verified": static_verified,
        "freshness_evidence": (str(evidence) if evidence
                               else default_evidence),
    }


class FrameMetrics:
    """FPS e latenza misurati sui frame reali (finestra scorrevole).

    ``fps`` è calcolato dagli istanti di completamento degli ultimi
    frame nella finestra; con meno di 2 frame è None (mai inventato).
    Latenza = tempo richiesta->frame pronto lato server.
    """

    def __init__(self, window_seconds: float = 5.0, max_samples: int = 240):
        self.window_seconds = float(window_seconds)
        self._times: deque[float] = deque(maxlen=max_samples)
        self._content_times: deque[float] = deque(maxlen=max_samples)
        self._latencies_ms: deque[float] = deque(maxlen=max_samples)
        self._latency_times: deque[float] = deque(maxlen=max_samples)
        self._byte_times: deque[float] = deque(maxlen=max_samples)
        self._last_present_at: Optional[float] = None
        self._last_content_at: Optional[float] = None
        self._last_content_age_ms: Optional[float] = None
        self._last_frame_cached: Optional[bool] = None
        self._last_static_verified = False
        self._bytes: deque[int] = deque(maxlen=max_samples)
        self.frames_total = 0
        self.last_engine: Optional[str] = None
        self.last_fallback_used = False
        self.last_fallback_reason: Optional[str] = None
        self._lock = threading.Lock()

    def record(self, latency_ms: float, frame_bytes: int = 0,
               engine: Optional[str] = None,
               fallback_used: bool = False,
               fallback_reason: Optional[str] = None,
               now: Optional[float] = None,
               frame_cached: Optional[bool] = None,
               content_age_ms: Optional[float] = None,
               static_verified: bool = False) -> dict[str, Any]:
        moment = time.monotonic() if now is None else float(now)
        with self._lock:
            self._times.append(moment)
            self._last_present_at = moment
            self._last_frame_cached = frame_cached
            self._last_static_verified = bool(static_verified)
            self._last_content_age_ms = content_age_ms
            if frame_cached is False:
                self._content_times.append(moment)
                self._last_content_at = moment
            elif frame_cached is None:
                self._content_times.append(moment)
                self._last_content_at = moment
            self._latencies_ms.append(max(0.0, float(latency_ms)))
            self._latency_times.append(moment)
            self._bytes.append(max(0, int(frame_bytes)))
            self._byte_times.append(moment)
            self.frames_total += 1
            self.last_engine = engine
            self.last_fallback_used = bool(fallback_used)
            self.last_fallback_reason = fallback_reason
            return self._snapshot_locked(moment)

    def snapshot(self, now: Optional[float] = None) -> dict[str, Any]:
        moment = time.monotonic() if now is None else float(now)
        with self._lock:
            return self._snapshot_locked(moment)

    def _snapshot_locked(self, moment: float) -> dict[str, Any]:
        while self._times and moment - self._times[0] > self.window_seconds:
            self._times.popleft()
        while self._content_times and moment - self._content_times[0] > self.window_seconds:
            self._content_times.popleft()
        while self._latency_times and moment - self._latency_times[0] > self.window_seconds:
            self._latency_times.popleft()
            if self._latencies_ms: self._latencies_ms.popleft()
        while self._byte_times and moment - self._byte_times[0] > self.window_seconds:
            self._byte_times.popleft()
            if self._bytes: self._bytes.popleft()
        def _fps(times):
            if len(times) < 2:
                return None
            span = times[-1] - times[0]
            return round((len(times) - 1) / span, 2) if span > 0 else None
        fps = _fps(self._times)
        content_fps = _fps(self._content_times)
        fps_invalid_reason = None
        # Burst di richieste status/screenshot (Entrambi) puo' produrre
        # 1166 fps: metrica implausibile, mai mostrarla come stream.
        if fps is not None and fps > 120:
            fps_invalid_reason = f"fps presentato implausibile ({fps}) scartato"
            fps = None
        if content_fps is not None and content_fps > 120:
            fps_invalid_reason = (
                f"fps contenuti implausibile ({content_fps}) scartato")
            content_fps = None
        # Se nessun frame presentato da >1s, fps presentato non è corrente.
        present_age_ms = (round((moment - self._last_present_at) * 1000, 2)
                          if self._last_present_at is not None else None)
        if present_age_ms is not None and present_age_ms > 1000:
            fps = None
        # content_age cresce col tempo reale dall'ultima presentazione:
        # il valore registrato era l'età al momento del record, non un
        # numero da restituire congelato a ogni snapshot successivo.
        if self._last_content_age_ms is not None \
                and self._last_present_at is not None:
            content_age_ms = round(
                self._last_content_age_ms
                + max(0.0, moment - self._last_present_at) * 1000, 2)
        elif self._last_content_at is not None:
            content_age_ms = round((moment - self._last_content_at) * 1000, 2)
        else:
            content_age_ms = None
        if self._last_content_at is not None \
                and moment - self._last_content_at > 1.0:
            content_fps = None
        latencies = sorted(self._latencies_ms)
        def percentile(fraction: float) -> Optional[float]:
            if not latencies:
                return None
            index = min(len(latencies) - 1,
                        int(round(fraction * (len(latencies) - 1))))
            return round(latencies[index], 2)
        return {
            "fps": fps,
            "presented_fps": fps,
            "content_fps": content_fps,
            "fps_invalid_reason": fps_invalid_reason,
            "present_age_ms": present_age_ms,
            "content_age_ms": content_age_ms,
            "frame_cached": self._last_frame_cached,
            # Vivo = presentato di recente E (contenuto fresco OPPURE
            # statico riverificato ora da DXGI: desktop fermo provato,
            # eta' 19,9 s inclusa, non e' uno stream morto/stale).
            # Ripresentare in loop un frame vecchio SENZA riverifica
            # resta non fresco.
            "static_verified": bool(
                self._last_static_verified
                and present_age_ms is not None
                and present_age_ms <= 1000),
            "content_stale": bool(
                content_age_ms is not None
                and content_age_ms > MAX_DXGI_CACHE_AGE_S * 1000
                and not self._last_static_verified),
            "stream_fresh": bool(
                present_age_ms is not None and present_age_ms <= 1000
                and content_age_ms is not None
                and (content_age_ms <= MAX_DXGI_CACHE_AGE_S * 1000
                     or self._last_static_verified)),
            # Statico verificato: frame presentati di recente ma
            # contenuto fermo oltre la soglia (desktop immobile, non
            # stream morto ne' fallback GDI).
            "stream_static": bool(
                present_age_ms is not None and present_age_ms <= 1000
                and self._last_frame_cached
                and content_age_ms is not None
                and content_age_ms > MAX_DXGI_CACHE_AGE_S * 1000),
            "content_fresh": bool(
                content_age_ms is not None
                and content_age_ms <= MAX_DXGI_CACHE_AGE_S * 1000),
            "fps_window_seconds": self.window_seconds,
            "frames_in_window": len(self._times),
            "frames_total": self.frames_total,
            "latency_ms": (round(self._latencies_ms[-1], 2)
                           if self._latencies_ms else None),
            "latency_avg_ms": (round(sum(latencies) / len(latencies), 2)
                               if latencies else None),
            "latency_p95_ms": percentile(0.95),
            "latency_max_ms": (round(latencies[-1], 2)
                               if latencies else None),
            "frame_bytes": self._bytes[-1] if self._bytes else None,
            "frame_bytes_avg": (int(sum(self._bytes) / len(self._bytes))
                                if self._bytes else None),
            "capture_engine": self.last_engine,
            "engine_label": engine_label(self.last_engine,
                                         self.last_fallback_used),
            "fallback_used": self.last_fallback_used,
            "fallback_reason": self.last_fallback_reason,
            "fallback_label": (engine_label(self.last_engine, True)
                               if self.last_fallback_used else None),
        }


# ---------------------------------------------------------------------------
# Errori
# ---------------------------------------------------------------------------

class CaptureError(Exception):
    """Errore di cattura con codice stabile per l'integrazione.

    ``phase``/``hresult``/``worker_exit_code`` sono valorizzati quando
    noti (diagnostica DXGI/worker), altrimenti None: mai inventati.
    """

    def __init__(self, message: str, code: str = "capture_failed",
                 phase: Optional[str] = None,
                 hresult: Optional[int] = None):
        super().__init__(message)
        self.code = code
        self.phase = phase
        self.hresult = hresult
        self.worker_exit_code: Optional[int] = None

    def diagnostic(self) -> dict[str, Any]:
        return {
            "code": self.code, "message": str(self),
            "phase": self.phase,
            "hresult": (format_hresult(self.hresult)
                        if self.hresult is not None else None),
            "hresult_name": (hresult_name(self.hresult)
                             if self.hresult is not None else None),
            "worker_exit_code": self.worker_exit_code,
        }


class CaptureUnavailable(CaptureError):
    def __init__(self, message: str):
        super().__init__(message, code="capture_unavailable")


class CaptureTimeout(CaptureError):
    def __init__(self, message: str):
        super().__init__(message, code="capture_timeout")


# ---------------------------------------------------------------------------
# Tipi pubblici
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Region:
    """Rettangolo in coordinate virtual-screen assolute (pixel fisici)."""

    x: int
    y: int
    width: int
    height: int

    def __post_init__(self) -> None:
        for name in ("x", "y", "width", "height"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int):
                raise CaptureError(f"Region.{name} deve essere un intero", "bad_region")
        if self.width <= 0 or self.height <= 0:
            raise CaptureError("Region width/height devono essere positivi", "bad_region")

    @property
    def right(self) -> int:
        return self.x + self.width

    @property
    def bottom(self) -> int:
        return self.y + self.height

    def intersect(self, other: "Region") -> Optional["Region"]:
        x = max(self.x, other.x)
        y = max(self.y, other.y)
        right = min(self.right, other.right)
        bottom = min(self.bottom, other.bottom)
        if right <= x or bottom <= y:
            return None
        return Region(x, y, right - x, bottom - y)

    def as_dict(self) -> dict[str, int]:
        return {"x": self.x, "y": self.y, "width": self.width, "height": self.height}


@dataclass(frozen=True)
class MonitorInfo:
    number: Optional[int]
    device_name: Optional[str]
    primary: bool
    left: int
    top: int
    width: int
    height: int

    @property
    def bounds(self) -> Region:
        return Region(self.left, self.top, self.width, self.height)

    def as_dict(self) -> dict[str, Any]:
        return {
            "number": self.number,
            "device_name": self.device_name,
            "primary": self.primary,
            "left": self.left,
            "top": self.top,
            "width": self.width,
            "height": self.height,
        }


@dataclass(frozen=True)
class CursorSprite:
    """Sprite cursore estratto da Windows, pronto per il compositing puro.

    kind="color": ``pixels`` BGRA con alpha (gia' risolta dalla maschera se
    il bitmap colore non aveva alpha). kind="mono": cursore monocromatico,
    ``and_mask``/``xor_mask`` BGRA da applicare come (dst AND a) XOR x.
    """

    kind: str
    width: int
    height: int
    hotspot_x: int
    hotspot_y: int
    pixels: bytes = b""
    and_mask: bytes = b""
    xor_mask: bytes = b""


@dataclass
class RawFrame:
    """Frame BGRA top-down, stride gia' rimosso, prima di crop/encode."""

    bgra: bytes
    width: int
    height: int
    left: int
    top: int
    engine: str
    device_name: Optional[str] = None
    primary: bool = False
    monitors: tuple[MonitorInfo, ...] = ()
    cursor_sprite: Optional[CursorSprite] = None
    cursor_position: Optional[tuple[int, int]] = None  # virtual-screen
    cursor_drawn: bool = False  # gia' disegnato dal motore (GDI)
    frame_cached: bool = False
    frame_age_ms: Optional[float] = None
    # Singolo monitor: int. Monitor "all": tupla delle versioni per
    # monitor (hashabile, distingue quale monitor è cambiato).
    content_version: Any = None
    # Istante monotonic in cui il frame è stato presentato/acquisito:
    # present_age_ms si misura da qui, non è un 0.0 dichiarato.
    presented_at: float = field(default_factory=time.monotonic)
    accumulated_frames: Optional[int] = None
    dirty_rect_count: Optional[int] = None
    dirty_area_pixels: Optional[int] = None
    protected_content_masked: bool = False
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def bounds(self) -> Region:
        return Region(self.left, self.top, self.width, self.height)


@dataclass(frozen=True)
class CaptureRequest:
    monitor: str = "1"
    region: Optional[Region] = None
    max_width: Optional[int] = DEFAULT_MAX_WIDTH
    quality: int = DEFAULT_JPEG_QUALITY
    include_cursor: bool = True
    engine: str = ENGINE_AUTO
    allow_fallback: bool = True
    acquire_timeout_ms: int = DEFAULT_ACQUIRE_TIMEOUT_MS
    # True (audit/screenshot one-shot): se DXGI serve un frame statico
    # riverificato oltre soglia, cattura pixel freschi via GDI e lo
    # dichiara (force_fresh_used), senza degradare lo stream normale
    # ne' spacciare il GDI per fallback. Se GDI fallisce resta il
    # frame DXGI statico verificato, con force_fresh_error dichiarato.
    force_fresh: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "monitor", normalize_monitor(self.monitor))
        if self.region is not None and not isinstance(self.region, Region):
            object.__setattr__(self, "region", parse_region(self.region))
        if self.max_width is not None:
            if isinstance(self.max_width, bool) or not isinstance(self.max_width, int):
                raise CaptureError("max_width deve essere un intero o None", "bad_request")
            if not 160 <= self.max_width <= 7680:
                raise CaptureError("max_width fuori intervallo 160..7680", "bad_request")
        if isinstance(self.quality, bool) or not isinstance(self.quality, int):
            raise CaptureError("quality deve essere un intero", "bad_request")
        if not 30 <= self.quality <= 95:
            raise CaptureError("quality fuori intervallo 30..95", "bad_request")
        engine = str(self.engine).strip().lower()
        aliases = {"dxgi": ENGINE_DXGI, "gdi": ENGINE_GDI, "linux": ENGINE_LINUX}
        engine = aliases.get(engine, engine)
        if engine not in {ENGINE_AUTO, ENGINE_DXGI, ENGINE_GDI, ENGINE_LINUX}:
            raise CaptureError(f"engine non valido: {self.engine}", "bad_request")
        object.__setattr__(self, "engine", engine)
        if not 10 <= int(self.acquire_timeout_ms) <= 10000:
            raise CaptureError("acquire_timeout_ms fuori intervallo 10..10000", "bad_request")

    def as_dict(self) -> dict[str, Any]:
        return {
            "monitor": self.monitor,
            "region": self.region.as_dict() if self.region else None,
            "max_width": self.max_width,
            "quality": self.quality,
            "include_cursor": bool(self.include_cursor),
            "engine": self.engine,
            "allow_fallback": bool(self.allow_fallback),
            "acquire_timeout_ms": int(self.acquire_timeout_ms),
            "force_fresh": bool(self.force_fresh),
        }

    @classmethod
    def from_dict(cls, payload: Any) -> "CaptureRequest":
        if not isinstance(payload, dict):
            raise CaptureError("richiesta di cattura non valida", "bad_request")
        allowed = {
            "monitor", "region", "max_width", "quality", "include_cursor",
            "engine", "allow_fallback", "acquire_timeout_ms",
            "force_fresh",
        }
        kwargs = {k: v for k, v in payload.items() if k in allowed}
        if "region" in kwargs:
            kwargs["region"] = parse_region(kwargs["region"])
        return cls(**kwargs)


@dataclass(frozen=True)
class CaptureResult:
    jpeg: bytes
    info: dict[str, Any]

    def __iter__(self):  # permette: jpeg, info = service.capture(...)
        yield self.jpeg
        yield self.info


# ---------------------------------------------------------------------------
# Helper puri (testabili su Linux)
# ---------------------------------------------------------------------------

#: v77-A: alias della vista mosaico (tutti gli schermi, coordinate
#: globali virtual-screen). ``mosaic``/``mosaico`` = ``all`` ovunque:
#: CLI, azione switch_monitor, stream, screenshot, command args.
MOSAIC_ALIASES = {"all", "tutti", "both", "mosaic", "mosaico",
                  "virtual", "virtual-desktop", "desktop"}


def normalize_monitor(monitor: Any) -> str:
    value = str(monitor if monitor is not None else "1").strip().lower()
    if value in MOSAIC_ALIASES:
        return "all"
    if value in {"primary", "principale"}:
        return "primary"
    if value.isdigit() and 1 <= int(value) <= 16:
        return str(int(value))
    raise CaptureError("Monitor non valido: usa il numero di un monitor rilevato, primary oppure all", "bad_monitor")


def parse_region(value: Any) -> Optional[Region]:
    if value is None:
        return None
    if isinstance(value, Region):
        return value
    if isinstance(value, dict):
        try:
            return Region(
                int(value["x"]), int(value["y"]),
                int(value["width"]), int(value["height"]),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise CaptureError(f"region non valida: {exc}", "bad_region") from exc
    if isinstance(value, (list, tuple)) and len(value) == 4:
        return Region(int(value[0]), int(value[1]), int(value[2]), int(value[3]))
    raise CaptureError("region deve essere {x,y,width,height}", "bad_region")


def scaled_dimensions(width: int, height: int, max_width: Optional[int]) -> tuple[int, int]:
    if not max_width or width <= max_width:
        return width, height
    return max_width, max(1, round(height * max_width / width))


def engine_order(engine: str, allow_fallback: bool, platform_name: str) -> list[str]:
    """Ordine dei motori da provare. Esplicito senza fallback = solo quello."""
    if platform_name != "win32":
        return [ENGINE_LINUX]
    if engine == ENGINE_AUTO:
        return [ENGINE_DXGI, ENGINE_GDI]
    if engine == ENGINE_DXGI:
        return [ENGINE_DXGI, ENGINE_GDI] if allow_fallback else [ENGINE_DXGI]
    if engine == ENGINE_GDI:
        return [ENGINE_GDI]
    raise CaptureError(f"engine {engine} non disponibile su Windows", "bad_request")


def format_hresult(hr: int) -> str:
    return f"0x{hr & 0xFFFFFFFF:08X}"


_HRESULT_NAMES = {
    0x00000000: "S_OK",
    0x80004005: "E_FAIL",
    0x80070005: "E_ACCESSDENIED",
    0x80070057: "E_INVALIDARG",
    0x8007000E: "E_OUTOFMEMORY",
    0x80004002: "E_NOINTERFACE",
    0x887A0001: "DXGI_ERROR_INVALID_CALL",
    0x887A0002: "DXGI_ERROR_NOT_FOUND",
    0x887A0003: "DXGI_ERROR_MORE_DATA",
    0x887A0004: "DXGI_ERROR_UNSUPPORTED",
    0x887A0005: "DXGI_ERROR_DEVICE_REMOVED",
    0x887A0006: "DXGI_ERROR_DEVICE_HUNG",
    0x887A0007: "DXGI_ERROR_DEVICE_RESET",
    0x887A0026: "DXGI_ERROR_ACCESS_LOST",
    0x887A0027: "DXGI_ERROR_WAIT_TIMEOUT",
    0x887A0029: "DXGI_ERROR_ACCESS_DENIED",
    0x887A002B: "DXGI_ERROR_SESSION_DISCONNECTED",
}


def hresult_name(hr: int) -> Optional[str]:
    return _HRESULT_NAMES.get(hr & 0xFFFFFFFF)


class DxgiError(CaptureError):
    """Fallimento DXGI diagnosticato: fase + HRESULT sempre nel messaggio."""

    def __init__(self, phase: str, hr: int, detail: str = ""):
        name = hresult_name(hr)
        message = f"DXGI {phase} fallita: HRESULT {format_hresult(hr)}"
        if name:
            message += f" ({name})"
        if detail:
            message += f" - {detail}"
        super().__init__(message, code="dxgi_error", phase=phase, hresult=hr)


def unpack_mapped_rows(buffer: Any, width: int, height: int,
                       row_pitch: int) -> bytes:
    """Righe BGRA da una staging texture mappata, con pitch validato.

    Un pitch minore della riga utile (o assurdo) indicherebbe una lettura
    fuori buffer: e' un errore dichiarato, mai un ``string_at`` cieco.
    """
    row = width * 4
    if width <= 0 or height <= 0 or width > 16384 or height > 16384:
        raise CaptureError(
            f"dimensioni texture DXGI non plausibili: {width}x{height}",
            "dxgi_error", phase="Map")
    if row_pitch < row or row_pitch > row + 1_048_576:
        raise CaptureError(
            f"row pitch DXGI non plausibile: {row_pitch} per riga da {row}",
            "dxgi_error", phase="Map")
    needed = row_pitch * (height - 1) + row
    if len(buffer) < needed:
        raise CaptureError(
            f"buffer mappato corto: {len(buffer)} < {needed}",
            "dxgi_error", phase="Map")
    if row_pitch == row:
        # Zero-copy quando il buffer e' gia' esattamente il frame
        # (bytes immutabili: restituire lo stesso oggetto e' sicuro).
        # Viste/bytearray invece vanno materializzati: il chiamante
        # DXGI smappa la texture subito dopo.
        if isinstance(buffer, bytes) and len(buffer) == row * height:
            return buffer
        return bytes(memoryview(buffer)[:row * height])
    # Righe via memoryview: niente bytes temporanei per riga.
    view = memoryview(buffer)
    out = bytearray(row * height)
    for i in range(height):
        src = i * row_pitch
        out[i * row:(i + 1) * row] = view[src:src + row]
    return bytes(out)


def _crop_bgra_mutable(data: Any, width: int, height: int,
                       rel: Region) -> bytearray:
    """Crop in un bytearray nuovo (validato): la pipeline vi compone
    il cursore in place senza copiare prima l'intero frame."""
    if len(data) != width * height * 4:
        raise CaptureError("buffer BGRA con dimensione incoerente", "bad_frame")
    if rel.x < 0 or rel.y < 0 or rel.right > width or rel.bottom > height:
        raise CaptureError("crop fuori dal frame", "bad_region")
    row = rel.width * 4
    start = rel.x * 4
    view = memoryview(data)
    out = bytearray(row * rel.height)
    for i in range(rel.height):
        src = ((rel.y + i) * width) * 4 + start
        out[i * row:(i + 1) * row] = view[src:src + row]
    return out


def crop_bgra(data: bytes, width: int, height: int, rel: Region) -> bytes:
    """Ritaglia ``rel`` (coordinate relative al frame) da un buffer BGRA."""
    if len(data) != width * height * 4:
        raise CaptureError("buffer BGRA con dimensione incoerente", "bad_frame")
    if rel.x < 0 or rel.y < 0 or rel.right > width or rel.bottom > height:
        raise CaptureError("crop fuori dal frame", "bad_region")
    if rel.x == 0 and rel.y == 0 and rel.width == width and rel.height == height:
        # Frame intero: zero-copy esplicito per bytes immutabili.
        return data if isinstance(data, bytes) else bytes(data)
    return bytes(_crop_bgra_mutable(data, width, height, rel))


def _sprite_would_draw(sprite: CursorSprite, origin_x: int, origin_y: int,
                       width: int, height: int) -> bool:
    """True se composite_cursor disegnerebbe almeno un pixel nel rettangolo.

    Serve a preservare il flag cursor_drawn (riferito all'intero frame)
    senza copiare il frame quando il cursore e' fuori dalla vista.
    """
    x0, y0 = max(0, origin_x), max(0, origin_y)
    x1 = min(width, origin_x + sprite.width)
    y1 = min(height, origin_y + sprite.height)
    if x1 <= x0 or y1 <= y0:
        return False
    if sprite.kind == "mono":
        return True
    pixels = sprite.pixels
    for dy in range(y0, y1):
        src = ((dy - origin_y) * sprite.width + (x0 - origin_x)) * 4
        if any(pixels[src + 3:src + (x1 - x0) * 4:4]):
            return True
    return False


def composite_cursor(
    frame: bytearray, width: int, height: int,
    sprite: CursorSprite, pos_x: int, pos_y: int,
) -> bool:
    """Compone lo sprite cursore nel frame BGRA. pos = hotspot, coord frame.

    Ritorna True se almeno un pixel e' stato disegnato. Clipping completo:
    un cursore a cavallo del bordo viene tagliato, mai scritto fuori buffer.
    Il rettangolo visibile e' clippato una volta sola; le righe sprite
    interamente opache/trasparenti vanno in blocco, il resto per-pixel.
    """
    if len(frame) != width * height * 4:
        raise CaptureError("buffer BGRA con dimensione incoerente", "bad_frame")
    origin_x = pos_x - sprite.hotspot_x
    origin_y = pos_y - sprite.hotspot_y
    x0, y0 = max(0, origin_x), max(0, origin_y)
    x1 = min(width, origin_x + sprite.width)
    y1 = min(height, origin_y + sprite.height)
    if x1 <= x0 or y1 <= y0:
        return False
    span = x1 - x0
    drawn = False
    if sprite.kind == "mono":
        and_mask, xor_mask = sprite.and_mask, sprite.xor_mask
        for dy in range(y0, y1):
            src_row = ((dy - origin_y) * sprite.width + (x0 - origin_x)) * 4
            dst_row = (dy * width + x0) * 4
            for k in range(span):
                src = src_row + k * 4
                dst = dst_row + k * 4
                for ch in range(3):
                    frame[dst + ch] = (
                        frame[dst + ch] & and_mask[src + ch]
                    ) ^ xor_mask[src + ch]
                frame[dst + 3] = 255
            drawn = True
        return drawn
    pixels = sprite.pixels
    opaque_alpha = b"\xff" * span
    transparent_alpha = b"\x00" * span
    for dy in range(y0, y1):
        src_row = ((dy - origin_y) * sprite.width + (x0 - origin_x)) * 4
        dst_row = (dy * width + x0) * 4
        segment = pixels[src_row:src_row + span * 4]
        alpha = segment[3::4]
        if alpha == opaque_alpha:
            frame[dst_row:dst_row + span * 4] = segment
            drawn = True
            continue
        if alpha == transparent_alpha:
            continue
        for k in range(span):
            src = src_row + k * 4
            dst = dst_row + k * 4
            a = pixels[src + 3]
            if a == 0:
                continue
            if a == 255:
                frame[dst:dst + 3] = pixels[src:src + 3]
            else:
                inv = 255 - a
                for ch in range(3):
                    frame[dst + ch] = (
                        pixels[src + ch] * a + frame[dst + ch] * inv
                    ) // 255
            frame[dst + 3] = 255
            drawn = True
    return drawn


def stitch_bgra(
    parts: Sequence[tuple[bytes, int, int, int, int]], virtual: Region
) -> bytes:
    """Unisce frame BGRA (data,w,h,left,top) nel rettangolo virtuale.

    Le zone non coperte da nessun monitor restano nere opache: e' la stessa
    semantica del VirtualScreen GDI con monitor di altezze diverse.
    """
    # Nero opaco in un pattern unico: allocazione+alpha in un passaggio
    # C (misurato ~2x rispetto a bytearray(n) + canvas[3::4] = ...).
    canvas = bytearray(b"\x00\x00\x00\xff"
                       * (virtual.width * virtual.height))
    for data, w, h, left, top in parts:
        if len(data) != w * h * 4:
            raise CaptureError("buffer BGRA con dimensione incoerente", "bad_frame")
        rel = Region(left, top, w, h).intersect(virtual)
        if rel is None:
            continue
        src_x = rel.x - left
        src_y = rel.y - top
        row = rel.width * 4
        view = memoryview(data)
        for i in range(rel.height):
            src = ((src_y + i) * w + src_x) * 4
            dst = ((rel.y - virtual.y + i) * virtual.width + (rel.x - virtual.x)) * 4
            canvas[dst:dst + row] = view[src:src + row]
    return bytes(canvas)


def _swap_rb(data: bytes) -> bytes:
    """RGBA -> BGRA (o viceversa) senza numpy."""
    out = bytearray(data)
    out[0::4] = data[2::4]
    out[2::4] = data[0::4]
    return bytes(out)


# ---------------------------------------------------------------------------
# Encode JPEG in memoria
# ---------------------------------------------------------------------------

def _encode_jpeg_pillow(
    bgra: Any, width: int, height: int, quality: int,
    out_width: int, out_height: int,
) -> bytes:
    from PIL import Image  # import pigro: Pillow non e' un requisito Windows

    # BGRX->RGB diretto: l'alpha del desktop non e' significativa
    # (GDI+ usa Format32bppRgb e la ignora). Il vecchio percorso
    # RGBA+resize+convert copiava un quarto canale, lo ridimensionava
    # e con alpha != 255 (es. 0 da DIB GDI) alterava anche i colori
    # nel resize alpha-pesato di Pillow. Con alpha 255 il JPEG e'
    # byte-identico; misurato ~25% piu' veloce a 1920x1080->1600.
    image = Image.frombytes("RGB", (width, height), bgra, "raw", "BGRX")
    if (out_width, out_height) != (width, height):
        image = image.resize((out_width, out_height), Image.LANCZOS)
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", quality=quality)
    return buffer.getvalue()


def encode_jpeg(
    bgra: Any, width: int, height: int, quality: int,
    max_width: Optional[int],
) -> tuple[bytes, int, int, str]:
    """BGRA -> JPEG in memoria. Su Windows preferisce GDI+ (niente Pillow),
    con Pillow come ripiego; su Linux usa Pillow. Mai file su disco."""
    out_width, out_height = scaled_dimensions(width, height, max_width)
    errors: list[str] = []
    if IS_WINDOWS:
        try:
            data = _encode_jpeg_gdiplus(bgra, width, height, quality,
                                         out_width, out_height)
            return data, out_width, out_height, "gdiplus"
        except Exception as exc:  # ripiego Pillow se presente
            errors.append(f"gdiplus: {exc}")
    try:
        data = _encode_jpeg_pillow(bgra, width, height, quality,
                                   out_width, out_height)
        return data, out_width, out_height, "pillow"
    except ImportError as exc:
        detail = "; ".join(errors) or str(exc)
        raise CaptureUnavailable(
            f"nessun encoder JPEG disponibile ({detail})") from exc
    except Exception as exc:
        detail = "; ".join(errors + [f"pillow: {exc}"])
        raise CaptureError(f"encode JPEG non riuscito ({detail})") from exc


def process_raw_frame(raw: RawFrame, request: CaptureRequest) -> CaptureResult:
    """Pipeline comune: crop regione -> cursore nella vista -> JPEG.

    Copie minime: senza crop e senza cursore visibile il buffer raw va
    all'encoder cosi' com'e'; con crop si copia solo la regione e il
    cursore si compone in place li' dentro; il frame intero viene
    copiato solo se il cursore va disegnato nella vista intera.
    """
    started = time.monotonic()
    if raw.width <= 0 or raw.height <= 0 \
            or raw.width > MAX_FRAME_DIMENSION \
            or raw.height > MAX_FRAME_DIMENSION \
            or raw.width * raw.height > MAX_FRAME_PIXELS:
        raise CaptureError(
            f"dimensioni frame non plausibili: {raw.width}x{raw.height}",
            "bad_frame")
    if len(raw.bgra) != raw.width * raw.height * 4:
        raise CaptureError("frame con dimensione incoerente", "bad_frame")

    shown = raw.bounds
    region_applied = None
    rel = Region(0, 0, raw.width, raw.height)
    data: Any = raw.bgra
    if request.region is not None:
        clipped = request.region.intersect(raw.bounds)
        if clipped is None:
            raise CaptureError(
                "region fuori dal monitor selezionato", "bad_region")
        rel = Region(clipped.x - raw.left, clipped.y - raw.top,
                     clipped.width, clipped.height)
        data = _crop_bgra_mutable(data, raw.width, raw.height, rel)
        shown = clipped
        region_applied = clipped.as_dict()

    cursor_drawn = bool(raw.cursor_drawn)
    if request.include_cursor and raw.cursor_sprite is not None \
            and raw.cursor_position is not None:
        sprite = raw.cursor_sprite
        cursor_x = raw.cursor_position[0] - raw.left
        cursor_y = raw.cursor_position[1] - raw.top
        origin_x = cursor_x - sprite.hotspot_x
        origin_y = cursor_y - sprite.hotspot_y
        overlaps_view = (
            origin_x < rel.right and origin_x + sprite.width > rel.x
            and origin_y < rel.bottom and origin_y + sprite.height > rel.y)
        if overlaps_view:
            mutable = data if isinstance(data, bytearray) \
                else bytearray(data)
            drawn_here = composite_cursor(
                mutable, shown.width, shown.height, sprite,
                cursor_x - rel.x, cursor_y - rel.y)
            data = mutable
            # Flag riferito all'intero frame (semantica storica): se
            # nella vista c'erano solo pixel trasparenti ma fuori
            # vista il cursore disegna, resta True.
            cursor_drawn = drawn_here or cursor_drawn or _sprite_would_draw(
                sprite, origin_x, origin_y, raw.width, raw.height)
        else:
            # Fuori vista: nessuna copia, flag dalla sola geometria/alpha.
            cursor_drawn = cursor_drawn or _sprite_would_draw(
                sprite, origin_x, origin_y, raw.width, raw.height)

    jpeg, out_w, out_h, encoder = encode_jpeg(
        data, shown.width, shown.height, request.quality, request.max_width)
    if not jpeg.startswith(b"\xff\xd8"):
        raise CaptureError("encoder JPEG ha prodotto dati non validi")

    info: dict[str, Any] = {
        "width": shown.width,
        "height": shown.height,
        "left": shown.x,
        "top": shown.y,
        "output_width": out_w,
        "output_height": out_h,
        "scale": (out_w / shown.width) if shown.width else 1.0,
        "monitor": request.monitor,
        "device_name": raw.device_name,
        "primary": raw.primary,
        "monitors": [m.as_dict() for m in raw.monitors],
        "capture_engine": raw.engine,
        "cursor_drawn": cursor_drawn,
        # Stato crop unico e coerente: toggle, regione richiesta e regione
        # effettivamente applicata dicono sempre la stessa cosa.
        "crop_enabled": region_applied is not None,
        "crop_applied": region_applied is not None,
        "crop_region": region_applied,
        "requested_region": (request.region.as_dict()
                             if request.region is not None else None),
        "region_applied": region_applied,
        "frame_cached": bool(raw.frame_cached),
        "frame_age_ms": raw.frame_age_ms,
        "content_static": False,
        "cache_revalidated": False,
        "cache_verified_age_ms": None,
        "frame_freshness": "fresh",
        "content_stale": False,
        "static_verified": False,
        "freshness_evidence": None,
        "force_fresh_requested": bool(request.force_fresh),
        "force_fresh_used": False,
        # content_age = età del contenuto all'acquisizione + tempo da
        # allora a ora; present_age = tempo reale dalla presentazione.
        "content_age_ms": (
            round(raw.frame_age_ms
                  + max(0.0, time.monotonic() - raw.presented_at) * 1000, 2)
            if raw.frame_age_ms is not None else None),
        "present_age_ms": round(
            max(0.0, time.monotonic() - raw.presented_at) * 1000, 2),
        "monitor_fallback": None,
        "content_version": raw.content_version,
        "accumulated_frames": raw.accumulated_frames,
        "dirty_rect_count": raw.dirty_rect_count,
        "dirty_area_pixels": raw.dirty_area_pixels,
        "cursor_position": (list(raw.cursor_position)
                            if raw.cursor_position else None),
        "protected_content_masked": bool(raw.protected_content_masked),
        "encoder": encoder,
        "format": "jpeg-stream",
        "elapsed_ms": round((time.monotonic() - started) * 1000, 2),
    }
    info.update(raw.extra)
    # Freschezza ricalcolata dai valori finali (extra inclusi): un
    # default False congelato non deve contraddire eta'/riverifica.
    info.update(frame_freshness(
        info.get("frame_cached"), info.get("frame_age_ms"),
        info.get("content_static"), info.get("cache_revalidated"),
        info.get("cache_verified_age_ms"),
        info.get("freshness_evidence")))
    info.setdefault("force_fresh_requested", bool(request.force_fresh))
    info.setdefault("force_fresh_used", False)
    # Fallback sempre dichiarato (mai chiave assente da interpretare):
    # GDI dopo un errore DXGI/worker è fallback, GDI chiesto è motore.
    fallback_errors = info.get("fallback_errors") or []
    info["fallback_used"] = bool(
        info.get("fallback_used") or fallback_errors
        or info.get("fallback_reason"))
    if fallback_errors and not info.get("fallback_reason"):
        info["fallback_reason"] = " | ".join(
            str(item) for item in fallback_errors)[:500]
    info.setdefault("fallback_reason", None)
    info.setdefault("fallback_errors", [])
    info["engine_label"] = engine_label(raw.engine, info["fallback_used"])
    info["fallback_label"] = (info["engine_label"]
                              if info["fallback_used"] else None)
    info["dxgi_active"] = raw.engine == ENGINE_DXGI
    # Coordinate: left/top/width/height = vista mostrata (post-crop);
    # monitor_bounds = monitor intero; semantic x/y sono relativi alla
    # vista, absolute = view origin + x/y. Dichiarato, non dedotto.
    info["view_bounds"] = {"left": shown.x, "top": shown.y,
                           "width": shown.width, "height": shown.height}
    info["monitor_bounds"] = {"left": raw.left, "top": raw.top,
                              "width": raw.width, "height": raw.height}
    info["coordinate_space"] = {
        "units": "virtual_screen_pixels",
        "view_origin": [shown.x, shown.y],
        "view_width": shown.width, "view_height": shown.height,
        "monitor_bounds": info["monitor_bounds"],
        "crop_applied": region_applied is not None,
        "semantic_to_absolute": "absolute = view_origin + semantic_xy",
    }
    info["latency_ms"] = info["elapsed_ms"]
    return CaptureResult(jpeg=jpeg, info=info)


# ---------------------------------------------------------------------------
# Strutture Win32 / COM (definite sempre: su Linux sono inerti)
# ---------------------------------------------------------------------------

class _MONITORINFOEXW(ctypes.Structure):
    _fields_ = [("cb_size", ctypes.c_uint32), ("rc_monitor", _RECT),
                ("rc_work", _RECT), ("flags", ctypes.c_uint32),
                ("device", ctypes.c_uint16 * 32)]


class _CURSORINFO(ctypes.Structure):
    _fields_ = [("cb_size", ctypes.c_uint32), ("flags", ctypes.c_uint32),
                ("h_cursor", ctypes.c_void_p), ("pt", _POINT)]


class _ICONINFO(ctypes.Structure):
    _fields_ = [("is_icon", ctypes.c_int32), ("hotspot_x", ctypes.c_uint32),
                ("hotspot_y", ctypes.c_uint32), ("hbm_mask", ctypes.c_void_p),
                ("hbm_color", ctypes.c_void_p)]


class _BITMAP(ctypes.Structure):
    _fields_ = [("type", ctypes.c_int32), ("width", ctypes.c_int32),
                ("height", ctypes.c_int32), ("width_bytes", ctypes.c_int32),
                ("planes", ctypes.c_uint16), ("bits_pixel", ctypes.c_uint16),
                ("bits", ctypes.c_void_p)]


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [("size", ctypes.c_uint32), ("width", ctypes.c_int32),
                ("height", ctypes.c_int32), ("planes", ctypes.c_uint16),
                ("bit_count", ctypes.c_uint16), ("compression", ctypes.c_uint32),
                ("size_image", ctypes.c_uint32), ("x_pels", ctypes.c_int32),
                ("y_pels", ctypes.c_int32), ("clr_used", ctypes.c_uint32),
                ("clr_important", ctypes.c_uint32)]


class _BITMAPINFO(ctypes.Structure):
    _fields_ = [("header", _BITMAPINFOHEADER), ("colors", ctypes.c_uint32 * 3)]


def _wide_str(units: Any) -> str:
    """Decodifica un array WCHAR (uint16) NUL-terminato."""
    raw = bytes(ctypes.string_at(ctypes.byref(units), len(units) * 2))
    return raw.decode("utf-16le", errors="replace").split("\x00", 1)[0]


def _require_windows(feature: str) -> None:
    if not IS_WINDOWS:
        raise CaptureUnavailable(f"{feature} disponibile solo su Windows")


_dll_cache: dict[str, Any] = {}
_dll_lock = threading.Lock()


def _win_dll(name: str) -> Any:
    """WinDLL con use_last_error=True, istanza unica per DLL.

    Senza use_last_error, ctypes.get_last_error() non riflette l'errore
    Win32 della chiamata appena fatta (il runtime puo' sovrascriverlo).
    Istanza unica: i prototipi impostati una volta valgono per tutti,
    perche' ctypes tiene le funzioni per-istanza di CDLL.
    """
    if not IS_WINDOWS:
        raise CaptureUnavailable(f"DLL {name} disponibile solo su Windows")
    with _dll_lock:
        dll = _dll_cache.get(name)
        if dll is None:
            dll = ctypes.WinDLL(name, use_last_error=True)
            _dll_cache[name] = dll
        return dll


_dpi_done = False
_dpi_lock = threading.Lock()


def _ensure_dpi_awareness() -> None:
    """Pixel fisici, non virtualizzati: senza, bounds e frame non coincidono
    con le coordinate di input su monitor con scaling != 100%."""
    global _dpi_done
    if _dpi_done or not IS_WINDOWS:
        return
    with _dpi_lock:
        if _dpi_done:
            return
        _setup_win_prototypes()
        user32 = _win_dll("user32")
        # Il flag si alza SOLO a successo: un fallimento transitorio
        # (o una DLL non ancora caricabile) va ritentato alla prossima
        # chiamata, non ricordato come "fatto" per sempre.
        try:
            # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
            if user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
                _dpi_done = True
                return
        except Exception:
            pass
        try:
            if user32.SetProcessDPIAware():
                _dpi_done = True
        except Exception:
            pass


def list_monitors() -> list[MonitorInfo]:
    """Monitor reali su Windows; lista vuota altrove (mai dati inventati)."""
    if not IS_WINDOWS:
        return []
    _ensure_dpi_awareness()
    user32 = _win_dll("user32")
    monitors: list[MonitorInfo] = []
    failures: list[str] = []
    callback_type = ctypes.WINFUNCTYPE(
        ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p,
        ctypes.POINTER(_RECT), ctypes.c_void_p, use_last_error=True)

    def _callback(h_monitor, _hdc, _rect, _data):
        info = _MONITORINFOEXW()
        info.cb_size = ctypes.sizeof(_MONITORINFOEXW)
        if not user32.GetMonitorInfoW(h_monitor, ctypes.byref(info)):
            # Mai saltare un monitor in silenzio: la lista parziale
            # sposterebbe gli indici posizionali e si catturerebbe
            # il monitor sbagliato dichiarandolo giusto.
            failures.append(
                f"GetMonitorInfoW errore {ctypes.get_last_error()}")
            return True
        if True:
            device = _wide_str(info.device) or None
            number = None
            if device and "DISPLAY" in device.upper():
                tail = device.upper().rsplit("DISPLAY", 1)[-1]
                if tail.isdigit():
                    number = int(tail)
            rect = info.rc_monitor
            if rect.right - rect.left <= 0 or rect.bottom - rect.top <= 0 \
                    or rect.right - rect.left > MAX_FRAME_DIMENSION \
                    or rect.bottom - rect.top > MAX_FRAME_DIMENSION:
                failures.append(
                    f"rettangolo monitor non plausibile: "
                    f"{rect.left},{rect.top}-{rect.right},{rect.bottom}")
                return True
            monitors.append(MonitorInfo(
                number=number, device_name=device,
                primary=bool(info.flags & 0x1),  # MONITORINFOF_PRIMARY
                left=rect.left, top=rect.top,
                width=rect.right - rect.left, height=rect.bottom - rect.top,
            ))
        return True

    callback = callback_type(_callback)
    if not user32.EnumDisplayMonitors(
            None, None, ctypes.cast(callback, ctypes.c_void_p), None):
        raise CaptureError(
            f"EnumDisplayMonitors non riuscito (errore {ctypes.get_last_error()})")
    if failures:
        raise CaptureError(
            "elenco monitor incompleto, cattura rifiutata invece di "
            "rischiare il monitor sbagliato: " + "; ".join(failures))
    monitors.sort(key=lambda m: (m.number is None, m.number or 0))
    return monitors


def _resolve_bounds(
    monitor: str, monitors: Sequence[MonitorInfo]
) -> tuple[Region, Optional[MonitorInfo], Optional[str]]:
    """(bounds, monitor scelto, monitor_fallback).

    ``monitor_fallback`` è None solo per corrispondenza esatta; ogni
    ripiego (primary assente, numero DISPLAY assente ma posizione
    presente) viene dichiarato con la ragione, mai posizionale
    silenzioso: chi guarda deve sapere che potrebbe non essere il
    monitor chiesto.
    """
    if not monitors:
        raise CaptureUnavailable("nessun monitor rilevato")
    if monitor == "all":
        left = min(m.left for m in monitors)
        top = min(m.top for m in monitors)
        right = max(m.left + m.width for m in monitors)
        bottom = max(m.top + m.height for m in monitors)
        if right - left > MAX_FRAME_DIMENSION \
                or bottom - top > MAX_FRAME_DIMENSION:
            raise CaptureError(
                f"desktop virtuale non plausibile: {right-left}x{bottom-top}",
                "bad_monitor")
        return Region(left, top, right - left, bottom - top), None, None
    if monitor == "primary":
        for item in monitors:
            if item.primary:
                return item.bounds, item, None
        item = monitors[0]
        return item.bounds, item, (
            "nessun monitor dichiarato primary: usato il primo "
            f"({item.device_name or item.number})")
    wanted = int(monitor)
    for item in monitors:
        if item.number == wanted:
            return item.bounds, item, None
    if 1 <= wanted <= len(monitors):
        item = monitors[wanted - 1]
        return item.bounds, item, (
            f"DISPLAY{wanted} non trovato tra i monitor rilevati: "
            f"usato il monitor in posizione {wanted} "
            f"({item.device_name or item.number})")
    raise CaptureError(f"Monitor {wanted} non trovato", "bad_monitor")


# ---------------------------------------------------------------------------
# Cursore: estrazione sprite (per DXGI) - best effort, mai fatale per il frame
# ---------------------------------------------------------------------------

def _dib_bits_32(h_bitmap: int, width: int, height: int) -> Optional[bytes]:
    # Solo sprite cursore: cap stretto, una dimensione assurda da
    # GetObject non deve diventare un'allocazione enorme.
    if not h_bitmap or not 1 <= width <= 1024 or not 1 <= height <= 2048 \
            or width * height > 1024 * 1024:
        return None
    gdi32 = _win_dll("gdi32")
    user32 = _win_dll("user32")
    screen_dc = user32.GetDC(None)
    if not screen_dc:
        return None
    try:
        bmi = _BITMAPINFO()
        bmi.header.size = ctypes.sizeof(_BITMAPINFOHEADER)
        bmi.header.width = width
        bmi.header.height = -height  # top-down
        bmi.header.planes = 1
        bmi.header.bit_count = 32
        buffer = ctypes.create_string_buffer(width * height * 4)
        lines = gdi32.GetDIBits(screen_dc, h_bitmap, 0, height, buffer,
                                ctypes.byref(bmi), 0)  # DIB_RGB_COLORS
        # Linee parziali = sprite troncato: rifiuta, non comporre
        # metà cursore spacciandolo per intero.
        if lines != height:
            return None
        return buffer.raw
    finally:
        user32.ReleaseDC(None, screen_dc)


def _extract_cursor_sprite() -> tuple[Optional[CursorSprite], Optional[tuple[int, int]]]:
    """Ritorna (sprite, posizione virtual-screen) o (None, posizione|None)."""
    _require_windows("cursore")
    _setup_win_prototypes()
    user32 = _win_dll("user32")
    gdi32 = _win_dll("gdi32")
    info = _CURSORINFO()
    info.cb_size = ctypes.sizeof(_CURSORINFO)
    if not user32.GetCursorInfo(ctypes.byref(info)):
        return None, None
    position = (info.pt.x, info.pt.y)
    if info.flags != 0x1 or not info.h_cursor:  # CURSOR_SHOWING
        return None, position
    icon = _ICONINFO()
    if not user32.GetIconInfo(info.h_cursor, ctypes.byref(icon)):
        return None, position
    try:
        color_bmp = _BITMAP()
        mask_bmp = _BITMAP()
        have_color = bool(icon.hbm_color) and bool(
            gdi32.GetObjectW(icon.hbm_color, ctypes.sizeof(_BITMAP),
                             ctypes.byref(color_bmp)))
        have_mask = bool(icon.hbm_mask) and bool(
            gdi32.GetObjectW(icon.hbm_mask, ctypes.sizeof(_BITMAP),
                             ctypes.byref(mask_bmp)))
        if icon.hotspot_x > 1024 or icon.hotspot_y > 1024:
            return None, position
        if have_color and 0 < color_bmp.width <= 1024 \
                and 0 < color_bmp.height <= 1024:
            width, height = color_bmp.width, color_bmp.height
            pixels = _dib_bits_32(icon.hbm_color, width, height)
            if pixels is None:
                return None, position
            if not any(pixels[3::4]):
                # Bitmap colore senza alpha: la trasparenza sta nella maschera
                # (bianco = trasparente, nero = opaco).
                mutable = bytearray(pixels)
                mask = _dib_bits_32(icon.hbm_mask, width, height) if have_mask else None
                for i in range(width * height):
                    transparent = mask is not None and mask[i * 4] > 127
                    mutable[i * 4 + 3] = 0 if transparent else 255
                pixels = bytes(mutable)
            return CursorSprite(
                "color", width, height, icon.hotspot_x, icon.hotspot_y,
                pixels=pixels), position
        if have_mask and 0 < mask_bmp.width <= 1024 \
                and 2 <= mask_bmp.height <= 2048:
            # Monocromatico: maschera alta il doppio, meta' AND sopra, XOR sotto.
            width, full_height = mask_bmp.width, mask_bmp.height
            height = full_height // 2
            mask = _dib_bits_32(icon.hbm_mask, width, full_height)
            if mask is None:
                return None, position
            half = width * height * 4
            return CursorSprite(
                "mono", width, height, icon.hotspot_x, icon.hotspot_y,
                and_mask=mask[:half], xor_mask=mask[half:half * 2]), position
        return None, position
    except Exception:
        return None, position
    finally:
        if icon.hbm_mask:
            gdi32.DeleteObject(icon.hbm_mask)
        if icon.hbm_color:
            gdi32.DeleteObject(icon.hbm_color)


# ---------------------------------------------------------------------------
# Motore GDI CaptureBlt via ctypes (fallback provato, niente PowerShell)
# ---------------------------------------------------------------------------

def _capture_gdi(request: CaptureRequest, monitors: list[MonitorInfo]) -> RawFrame:
    _require_windows("cattura GDI")
    _ensure_dpi_awareness()
    user32 = _win_dll("user32")
    gdi32 = _win_dll("gdi32")
    bounds, selected, monitor_fallback = _resolve_bounds(
        request.monitor, monitors)
    width, height = bounds.width, bounds.height
    if width <= 0 or height <= 0 or width > MAX_FRAME_DIMENSION \
            or height > MAX_FRAME_DIMENSION \
            or width * height > MAX_FRAME_PIXELS:
        raise CaptureError(
            f"dimensioni GDI non plausibili: {width}x{height}", "bad_frame")

    screen_dc = user32.GetDC(None)
    if not screen_dc:
        raise CaptureError(
            f"GetDC non riuscito (errore {ctypes.get_last_error()})")
    mem_dc = None
    bitmap = None
    old_object = None
    try:
        mem_dc = gdi32.CreateCompatibleDC(screen_dc)
        if not mem_dc:
            raise CaptureError(
                "CreateCompatibleDC non riuscito "
                f"(errore {ctypes.get_last_error()})")
        bmi = _BITMAPINFO()
        bmi.header.size = ctypes.sizeof(_BITMAPINFOHEADER)
        bmi.header.width = width
        bmi.header.height = -height  # top-down: niente flip verticale
        bmi.header.planes = 1
        bmi.header.bit_count = 32
        bits = ctypes.c_void_p()
        bitmap = gdi32.CreateDIBSection(
            mem_dc, ctypes.byref(bmi), 0, ctypes.byref(bits), None, 0)
        if not bitmap or not bits.value:
            raise CaptureError(
                "CreateDIBSection non riuscito "
                f"(errore {ctypes.get_last_error()})")
        old_object = gdi32.SelectObject(mem_dc, bitmap)
        # HGDI_ERROR = (HGDIOBJ)-1: senza controllo, BitBlt disegnerebbe
        # sulla bitmap di default 1x1 e si leggerebbe spazzatura.
        if not old_object or old_object == ctypes.c_void_p(-1).value:
            old_object = None
            raise CaptureError(
                "SelectObject non riuscito "
                f"(errore {ctypes.get_last_error()})")
        # SRCCOPY | CAPTUREBLT: include finestre layered/overlay composte.
        if not gdi32.BitBlt(mem_dc, 0, 0, width, height, screen_dc,
                            bounds.x, bounds.y, 0x00CC0020 | 0x40000000):
            raise CaptureError(
                f"BitBlt CaptureBlt non riuscito (errore {ctypes.get_last_error()})")
        cursor_drawn = False
        if request.include_cursor:
            cursor_drawn = _draw_cursor_gdi(mem_dc, bounds)
        gdi32.GdiFlush()
        data = ctypes.string_at(bits.value, width * height * 4)
    finally:
        if mem_dc and old_object:
            gdi32.SelectObject(mem_dc, old_object)
        if bitmap:
            gdi32.DeleteObject(bitmap)
        if mem_dc:
            gdi32.DeleteDC(mem_dc)
        user32.ReleaseDC(None, screen_dc)

    return RawFrame(
        bgra=data, width=width, height=height, left=bounds.x, top=bounds.y,
        engine=ENGINE_GDI,
        device_name=selected.device_name if selected else None,
        primary=bool(selected and selected.primary),
        monitors=tuple(monitors), cursor_drawn=cursor_drawn,
        extra={"monitor_fallback": monitor_fallback},
    )


def _draw_cursor_gdi(mem_dc: int, bounds: Region) -> bool:
    """DrawIconEx del cursore hardware; un fallimento non uccide il frame."""
    try:
        user32 = _win_dll("user32")
        gdi32 = _win_dll("gdi32")
        info = _CURSORINFO()
        info.cb_size = ctypes.sizeof(_CURSORINFO)
        if not user32.GetCursorInfo(ctypes.byref(info)):
            return False
        if info.flags != 0x1 or not info.h_cursor:
            return False
        x = info.pt.x - bounds.x
        y = info.pt.y - bounds.y
        if x < -256 or y < -256 or x >= bounds.width + 256 or y >= bounds.height + 256:
            return False  # cursore su un altro monitor
        icon = _ICONINFO()
        if user32.GetIconInfo(info.h_cursor, ctypes.byref(icon)):
            x -= icon.hotspot_x
            y -= icon.hotspot_y
            if icon.hbm_mask:
                gdi32.DeleteObject(icon.hbm_mask)
            if icon.hbm_color:
                gdi32.DeleteObject(icon.hbm_color)
        return bool(user32.DrawIconEx(
            mem_dc, x, y, info.h_cursor, 0, 0, 0, None, 0x3))  # DI_NORMAL
    except Exception:
        return False


# ---------------------------------------------------------------------------
# Encode JPEG via GDI+ (Windows senza Pillow), stream solo in memoria
# ---------------------------------------------------------------------------

class _GdiplusStartupInput(ctypes.Structure):
    _fields_ = [("version", ctypes.c_uint32), ("debug_callback", ctypes.c_void_p),
                ("suppress_background", ctypes.c_int32),
                ("suppress_codecs", ctypes.c_int32)]


class _EncoderParameter(ctypes.Structure):
    _fields_ = [("guid", _GUID), ("number_of_values", ctypes.c_uint32),
                ("type", ctypes.c_uint32), ("value", ctypes.c_void_p)]


class _EncoderParameters(ctypes.Structure):
    _fields_ = [("count", ctypes.c_uint32),
                ("parameter", _EncoderParameter * 1)]


_gdiplus_token: Optional[int] = None
_JPEG_ENCODER_CLSID = "557cf401-1a04-11d3-9a73-0000f81ef32e"
_JPEG_QUALITY_GUID = "1d5be4b5-fa4a-452d-9cdd-5db35105e7eb"
_PIXEL_FORMAT_32BPP_RGB = 139273  # Format32bppRgb: byte B,G,R,x in memoria


def _ensure_gdiplus() -> Any:
    global _gdiplus_token
    _setup_win_prototypes()
    gdiplus = _win_dll("gdiplus")
    if _gdiplus_token is None:
        startup = _GdiplusStartupInput(1, None, 0, 0)
        token = ctypes.c_size_t()
        status = gdiplus.GdiplusStartup(ctypes.byref(token),
                                        ctypes.byref(startup), None)
        if status != 0:
            raise CaptureError(f"GdiplusStartup status {status}")
        # Token tenuto per la vita del processo worker: shutdown/restart
        # ripetuti di GDI+ sono una fonte nota di crash.
        _gdiplus_token = token.value
    return gdiplus


def _encode_jpeg_gdiplus(
    bgra: Any, width: int, height: int, quality: int,
    out_width: int, out_height: int,
) -> bytes:
    _require_windows("encoder GDI+")
    gdiplus = _ensure_gdiplus()
    ole32 = _win_dll("ole32")
    kernel32 = _win_dll("kernel32")

    def check(status: int, what: str) -> None:
        if status != 0:
            raise CaptureError(f"{what} status GDI+ {status}")

    # Il buffer deve restare vivo finche' il bitmap sorgente esiste:
    # GdipCreateBitmapFromScan0 non copia i pixel. Se bgra e' gia'
    # scrivibile (bytearray di crop/cursore) scan0 lo vista senza
    # copia; per bytes immutabili si copia, come prima.
    try:
        scan0 = (ctypes.c_char * len(bgra)).from_buffer(bgra)
    except (TypeError, ValueError):
        scan0 = ctypes.create_string_buffer(bytes(bgra), len(bgra))
    source = ctypes.c_void_p()
    scaled = ctypes.c_void_p()
    graphics = ctypes.c_void_p()
    stream = ctypes.c_void_p()
    try:
        # Dentro il try: se la creazione fallisce ma valorizza source,
        # il finally lo rilascia invece di perderlo.
        check(gdiplus.GdipCreateBitmapFromScan0(
            width, height, width * 4, _PIXEL_FORMAT_32BPP_RGB, scan0,
            ctypes.byref(source)), "GdipCreateBitmapFromScan0")
        image = source
        if (out_width, out_height) != (width, height):
            check(gdiplus.GdipCreateBitmapFromScan0(
                out_width, out_height, 0, _PIXEL_FORMAT_32BPP_RGB, None,
                ctypes.byref(scaled)), "GdipCreateBitmapFromScan0 (scaled)")
            check(gdiplus.GdipGetImageGraphicsContext(
                scaled, ctypes.byref(graphics)), "GdipGetImageGraphicsContext")
            # InterpolationModeHighQualityBicubic = 7
            gdiplus.GdipSetInterpolationMode(graphics, 7)
            check(gdiplus.GdipDrawImageRectI(
                graphics, source, 0, 0, out_width, out_height),
                "GdipDrawImageRectI")
            image = scaled
        if ole32.CreateStreamOnHGlobal(None, True, ctypes.byref(stream)) != 0 \
                or not stream.value:
            raise CaptureError("CreateStreamOnHGlobal non riuscito")
        quality_value = ctypes.c_int32(quality)
        params = _EncoderParameters()
        params.count = 1
        params.parameter[0].guid = _GUID.parse(_JPEG_QUALITY_GUID)
        params.parameter[0].number_of_values = 1
        params.parameter[0].type = 4  # EncoderParameterValueTypeLong
        params.parameter[0].value = ctypes.cast(
            ctypes.byref(quality_value), ctypes.c_void_p)
        clsid = _GUID.parse(_JPEG_ENCODER_CLSID)
        check(gdiplus.GdipSaveImageToStream(
            image, stream, ctypes.byref(clsid), ctypes.byref(params)),
            "GdipSaveImageToStream")
        h_global = ctypes.c_void_p()
        if ole32.GetHGlobalFromStream(stream, ctypes.byref(h_global)) != 0 \
                or not h_global.value:
            raise CaptureError("GetHGlobalFromStream non riuscito")
        size = kernel32.GlobalSize(h_global)
        locked = kernel32.GlobalLock(h_global)
        if not locked or not size:
            raise CaptureError("GlobalLock non riuscito")
        try:
            return ctypes.string_at(locked, size)
        finally:
            kernel32.GlobalUnlock(h_global)
    finally:
        if stream.value:
            _com_release(stream.value)
        if graphics.value:
            gdiplus.GdipDeleteGraphics(graphics)
        if scaled.value:
            gdiplus.GdipDisposeImage(scaled)
        if source.value:
            gdiplus.GdipDisposeImage(source)


# ---------------------------------------------------------------------------
# COM: helper minimi via vtable (solo Windows a runtime)
# ---------------------------------------------------------------------------

def _com_fn(ptr: int, index: int, restype: Any,
            argtypes: Sequence[Any]) -> Any:
    if not ptr:
        raise CaptureError("chiamata COM su puntatore nullo", "com_error")
    if not 0 <= index <= 256:
        raise CaptureError(f"indice vtable COM non plausibile: {index}",
                           "com_error")
    vtable = ctypes.cast(ptr, ctypes.POINTER(ctypes.c_void_p))[0]
    if not vtable:
        raise CaptureError("vtable COM nulla", "com_error")
    fn_address = ctypes.cast(vtable, ctypes.POINTER(ctypes.c_void_p))[index]
    if not fn_address:
        raise CaptureError(f"slot vtable COM {index} nullo", "com_error")
    fn_type = ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes,
                                 use_last_error=True)
    return fn_type(fn_address)


def _com_call(ptr: int, index: int, argtypes: Sequence[Any], *args: Any) -> int:
    """Chiama un metodo COM che ritorna HRESULT, ritorna HRESULT int32."""
    return int(_com_fn(ptr, index, ctypes.c_int32, argtypes)(ptr, *args))


def _com_call_void(ptr: int, index: int, argtypes: Sequence[Any],
                   *args: Any) -> None:
    """Chiama un metodo COM ``void`` (GetDesc, CopyResource, Unmap).

    Leggere un HRESULT da una funzione void significa interpretare EAX
    spazzatura: puo' sembrare un fallimento a caso. Mai farlo.
    """
    _com_fn(ptr, index, None, argtypes)(ptr, *args)


def _com_release(ptr: Optional[int]) -> None:
    if ptr:
        try:
            _com_call(ptr, 2, [])  # IUnknown::Release
        except Exception:
            pass


def _com_query_interface(ptr: int, iid_text: str) -> int:
    iid = _GUID.parse(iid_text)
    out = ctypes.c_void_p()
    hr = _com_call(ptr, 0, [ctypes.POINTER(_GUID), ctypes.POINTER(ctypes.c_void_p)],
                   ctypes.byref(iid), ctypes.byref(out))
    if hr < 0 or not out.value:
        _com_release(out.value)  # valorizzato nonostante l'errore: non perderlo
        raise CaptureError(
            f"QueryInterface {iid_text} HRESULT {format_hresult(hr)}"
            + (f" ({hresult_name(hr)})" if hresult_name(hr) else ""),
            "com_error", phase="QueryInterface", hresult=hr)
    return int(out.value)


# ---------------------------------------------------------------------------
# Rilevamento WGC: presenza del tipo WinRT, mai dichiarata attiva
# ---------------------------------------------------------------------------

_wgc_type_present: Optional[bool] = None
_wgc_failed_at: Optional[float] = None
_WGC_FAILURE_COOLDOWN_S = 60.0
_wgc_lock = threading.Lock()


def _detect_wgc_type() -> Optional[bool]:
    """True/False su Windows (tipo GraphicsCaptureSession attivabile),
    None se non determinabile. Non implica che WGC sia in uso.

    Un esito determinato (True/False) si cachea: la presenza del tipo
    non cambia a runtime. Un fallimento del probe NON si cachea come
    verdetto: si ricorda solo l'istante e si riprova dopo un cooldown,
    cosi' un errore transitorio di combase non diventa "WGC assente"
    per sempre ne' un probe ripetuto a ogni poll.
    """
    global _wgc_type_present, _wgc_failed_at
    if not IS_WINDOWS:
        return False
    if _wgc_type_present is not None:
        return _wgc_type_present
    with _wgc_lock:
        if _wgc_type_present is not None:
            return _wgc_type_present
        if _wgc_failed_at is not None and \
                time.monotonic() - _wgc_failed_at < _WGC_FAILURE_COOLDOWN_S:
            return None
        try:
            _setup_win_prototypes()
            combase = _win_dll("combase")
            # RO_INIT_MULTITHREADED = 1; RPC_E_CHANGED_MODE (0x80010106)
            # significa apartment gia' inizializzato: va bene lo stesso.
            hr = combase.RoInitialize(1)
            if hr < 0 and (hr & 0xFFFFFFFF) != 0x80010106:
                raise CaptureError(
                    f"RoInitialize HRESULT {format_hresult(hr)}")
            name = "Windows.Graphics.Capture.GraphicsCaptureSession"
            hstring = ctypes.c_void_p()
            hr = combase.WindowsCreateString(
                ctypes.c_wchar_p(name), len(name), ctypes.byref(hstring))
            if hr < 0 or not hstring.value:
                if hstring.value:
                    combase.WindowsDeleteString(hstring)
                raise CaptureError(
                    f"WindowsCreateString HRESULT {format_hresult(hr)}")
            try:
                factory_iid = _GUID.parse(
                    "00000035-0000-0000-c000-000000000046")
                factory = ctypes.c_void_p()
                hr = combase.RoGetActivationFactory(
                    hstring, ctypes.byref(factory_iid),
                    ctypes.byref(factory))
                if hr < 0:
                    _com_release(factory.value)
                    if (hr & 0xFFFFFFFF) not in (0x80040154, 0x80004002):
                        # Errore non deterministico: fallimento del
                        # probe (cooldown), non verdetto "assente".
                        raise CaptureError(
                            "RoGetActivationFactory HRESULT "
                            f"{format_hresult(hr)}")
                    # REGDB_E_CLASSNOTREG / E_NOINTERFACE = tipo
                    # assente: esito determinato, cacheabile.
                    _wgc_type_present = False
                else:
                    _wgc_type_present = bool(factory.value)
                    _com_release(factory.value)
            finally:
                combase.WindowsDeleteString(hstring)
            _wgc_failed_at = None
        except Exception:
            _wgc_failed_at = time.monotonic()
            return None
        return _wgc_type_present


def _dxgi_libraries_present() -> bool:
    if not IS_WINDOWS:
        return False
    try:
        _win_dll("dxgi")
        _win_dll("d3d11")
        return True
    except Exception:
        return False


_prototypes_done = False
_prototypes_lock = threading.Lock()


def _setup_win_prototypes() -> None:
    """Prototipi ctypes espliciti: senza, su Windows x64 gli handle e i
    puntatori COM passati/ritornati come int Python verrebbero troncati a
    32 bit dal default ctypes. Idempotente, solo Windows."""
    global _prototypes_done
    if _prototypes_done or not IS_WINDOWS:
        return
    # Lock + flag solo a successo (in fondo): se una DLL manca a meta'
    # setup, la prossima chiamata riprova invece di usare funzioni
    # senza prototipo (handle troncati a 32 bit su x64).
    _prototypes_lock.acquire()
    try:
        if _prototypes_done:
            return
        _setup_win_prototypes_locked()
        _prototypes_done = True
    finally:
        _prototypes_lock.release()


def _setup_win_prototypes_locked() -> None:
    vp = ctypes.c_void_p
    i32, u32, boolean = ctypes.c_int32, ctypes.c_uint32, ctypes.c_bool
    user32, gdi32 = _win_dll("user32"), _win_dll("gdi32")
    gdiplus, ole32 = _win_dll("gdiplus"), _win_dll("ole32")
    kernel32, combase = _win_dll("kernel32"), _win_dll("combase")
    dxgi, d3d11 = _win_dll("dxgi"), _win_dll("d3d11")

    def proto(fn: Any, restype: Any, argtypes: list) -> None:
        fn.restype = restype
        fn.argtypes = argtypes

    proto(user32.SetProcessDpiAwarenessContext, boolean, [vp])
    proto(user32.SetProcessDPIAware, boolean, [])
    proto(user32.EnumDisplayMonitors, boolean, [vp, vp, vp, vp])
    proto(user32.GetMonitorInfoW, boolean, [vp, ctypes.POINTER(_MONITORINFOEXW)])
    proto(user32.GetDC, vp, [vp])
    proto(user32.ReleaseDC, ctypes.c_int, [vp, vp])
    proto(user32.GetCursorInfo, boolean, [ctypes.POINTER(_CURSORINFO)])
    proto(user32.GetIconInfo, boolean, [vp, ctypes.POINTER(_ICONINFO)])
    proto(user32.DrawIconEx, boolean,
          [vp, ctypes.c_int, ctypes.c_int, vp, ctypes.c_int, ctypes.c_int,
           ctypes.c_uint, vp, ctypes.c_uint])
    proto(gdi32.CreateCompatibleDC, vp, [vp])
    proto(gdi32.CreateDIBSection, vp,
          [vp, ctypes.POINTER(_BITMAPINFO), ctypes.c_uint,
           ctypes.POINTER(vp), vp, u32])
    proto(gdi32.SelectObject, vp, [vp, vp])
    proto(gdi32.BitBlt, boolean,
          [vp, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, vp,
           ctypes.c_int, ctypes.c_int, u32])
    proto(gdi32.DeleteObject, boolean, [vp])
    proto(gdi32.DeleteDC, boolean, [vp])
    proto(gdi32.GetObjectW, ctypes.c_int,
          [vp, ctypes.c_int, ctypes.POINTER(_BITMAP)])
    proto(gdi32.GetDIBits, ctypes.c_int,
          [vp, vp, ctypes.c_uint, ctypes.c_uint, vp,
           ctypes.POINTER(_BITMAPINFO), ctypes.c_uint])
    proto(gdi32.GdiFlush, boolean, [])
    proto(gdiplus.GdiplusStartup, i32,
          [ctypes.POINTER(ctypes.c_size_t),
           ctypes.POINTER(_GdiplusStartupInput), vp])
    proto(gdiplus.GdipCreateBitmapFromScan0, i32,
          [ctypes.c_int, ctypes.c_int, ctypes.c_int, i32, vp,
           ctypes.POINTER(vp)])
    proto(gdiplus.GdipGetImageGraphicsContext, i32, [vp, ctypes.POINTER(vp)])
    proto(gdiplus.GdipSetInterpolationMode, i32, [vp, ctypes.c_int])
    proto(gdiplus.GdipDrawImageRectI, i32,
          [vp, vp, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int])
    proto(gdiplus.GdipSaveImageToStream, i32,
          [vp, vp, ctypes.POINTER(_GUID), ctypes.POINTER(_EncoderParameters)])
    proto(gdiplus.GdipDeleteGraphics, i32, [vp])
    proto(gdiplus.GdipDisposeImage, i32, [vp])
    proto(ole32.CreateStreamOnHGlobal, i32, [vp, boolean, ctypes.POINTER(vp)])
    proto(ole32.GetHGlobalFromStream, i32, [vp, ctypes.POINTER(vp)])
    proto(kernel32.GlobalSize, ctypes.c_size_t, [vp])
    proto(kernel32.GlobalLock, vp, [vp])
    proto(kernel32.GlobalUnlock, boolean, [vp])
    proto(combase.RoInitialize, i32, [i32])
    proto(combase.WindowsCreateString, i32,
          [ctypes.c_wchar_p, u32, ctypes.POINTER(vp)])
    proto(combase.WindowsDeleteString, i32, [vp])
    proto(combase.RoGetActivationFactory, i32,
          [vp, ctypes.POINTER(_GUID), ctypes.POINTER(vp)])
    proto(dxgi.CreateDXGIFactory1, i32,
          [ctypes.POINTER(_GUID), ctypes.POINTER(vp)])
    proto(d3d11.D3D11CreateDevice, i32,
          [vp, u32, vp, u32, vp, u32, u32, ctypes.POINTER(vp),
           ctypes.POINTER(u32), ctypes.POINTER(vp)])


# ---------------------------------------------------------------------------
# Motore DXGI Desktop Duplication via ctypes/COM
#
# Indici vtable dalle interfacce documentate Microsoft (IUnknown 0..2):
#   IDXGIFactory1::EnumAdapters1 = 12
#   IDXGIAdapter::EnumOutputs = 7
#   IDXGIOutput::GetDesc = 7 ; IDXGIOutput1::DuplicateOutput = 22
#   IDXGIOutputDuplication: GetDesc 7, AcquireNextFrame 8, ReleaseFrame 14
#   ID3D11Device::CreateTexture2D = 5 (CreateBuffer=3, CreateTexture1D=4)
#   ID3D11DeviceContext (DeviceChild 3..6, poi VSSetConstantBuffers=7,
#   PSSetShaderResources=8, PSSetShader=9, PSSetSamplers=10, VSSetShader=11,
#   DrawIndexed=12, Draw=13, Map=14, Unmap=15, PSSetConstantBuffers=16,
#   IASetInputLayout=17, IASetVertexBuffers=18, IASetIndexBuffer=19,
#   DrawIndexedInstanced=20, DrawInstanced=21, GSSetConstantBuffers=22,
#   GSSetShader=23, IASetPrimitiveTopology=24, VSSetShaderResources=25,
#   VSSetSamplers=26, Begin=27, End=28, GetData=29, SetPredication=30,
#   GSSetShaderResources=31, GSSetSamplers=32, OMSetRenderTargets=33,
#   OMSetRenderTargetsAndUnorderedAccessViews=34, OMSetBlendState=35,
#   OMSetDepthStencilState=36, SOSetTargets=37, DrawAuto=38,
#   DrawIndexedInstancedIndirect=39, DrawInstancedIndirect=40, Dispatch=41,
#   DispatchIndirect=42, RSSetState=43, RSSetViewports=44,
#   RSSetScissorRects=45, CopySubresourceRegion=46, CopyResource=47).
#   ATTENZIONE: CopyResource=45 (usato in v24) chiama RSSetScissorRects
#   con (staging_ptr come NumRects, texture_ptr come array di RECT): il
#   driver legge un numero enorme di rettangoli -> access violation sul PC.
#   ID3D11Texture2D::GetDesc = 10 (Resource: GetType=7, SetEviction=8,
#   GetEviction=9). IDXGIResource (QI dalla risorsa AcquireNextFrame) e'
#   la base di ID3D11Resource lato DXGI; qui si chiede direttamente
#   ID3D11Texture2D, senza slot propri da chiamare.
#   GetDesc (output/duplication/texture), CopyResource e Unmap sono void:
#   vanno chiamati con _com_call_void, mai leggendo un finto HRESULT.
# Ogni HRESULT negativo solleva CaptureError: il chiamante degrada a GDI.
# ---------------------------------------------------------------------------

VTABLE = {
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
    "context_copy_resource": 47,
    "texture2d_get_desc": 10,
}

IID_IDXGI_FACTORY1 = "770aae78-f26f-4dba-a829-253c83d1b387"
IID_IDXGI_OUTPUT1 = "00cddea8-939b-4b83-a340-a685226666cc"
IID_ID3D11_TEXTURE2D = "6f15aaf2-d208-4e89-9ab4-489535d34f9c"
IID_IDXGI_RESOURCE = "035f3ab4-482e-4e50-b41f-8a7f8bd8960b"  # riferimento

DXGI_FORMAT_B8G8R8A8_UNORM = 87
DXGI_FORMAT_R8G8B8A8_UNORM = 28
DXGI_ERROR_WAIT_TIMEOUT = 0x887A0027
DXGI_ERROR_ACCESS_LOST = 0x887A0026
DXGI_ERROR_DEVICE_REMOVED = 0x887A0005
DXGI_ERROR_NOT_FOUND = 0x887A0002
DXGI_ERROR_MORE_DATA = 0x887A0003
D3D11_USAGE_STAGING = 3
D3D11_CPU_ACCESS_READ = 0x20000
D3D11_MAP_READ = 1
D3D11_CREATE_DEVICE_BGRA_SUPPORT = 0x20
D3D_DRIVER_TYPE_UNKNOWN = 0
D3D11_SDK_VERSION = 7


class _DXGI_OUTPUT_DESC(ctypes.Structure):
    _fields_ = [("device_name", ctypes.c_uint16 * 32),
                ("desktop_coordinates", _RECT),
                ("attached_to_desktop", ctypes.c_int32),
                ("rotation", ctypes.c_uint32),
                ("monitor", ctypes.c_void_p)]


class _DXGI_MODE_DESC(ctypes.Structure):
    _fields_ = [("width", ctypes.c_uint32), ("height", ctypes.c_uint32),
                ("refresh_num", ctypes.c_uint32), ("refresh_den", ctypes.c_uint32),
                ("format", ctypes.c_uint32), ("scanline_order", ctypes.c_uint32),
                ("scaling", ctypes.c_uint32)]


class _DXGI_OUTDUPL_DESC(ctypes.Structure):
    _fields_ = [("mode_desc", _DXGI_MODE_DESC), ("rotation", ctypes.c_uint32),
                ("desktop_image_in_system_memory", ctypes.c_int32)]


class _DXGI_OUTDUPL_POINTER_POSITION(ctypes.Structure):
    _fields_ = [("position", _POINT), ("visible", ctypes.c_int32)]


class _DXGI_OUTDUPL_FRAME_INFO(ctypes.Structure):
    _fields_ = [("last_present_time", ctypes.c_int64),
                ("last_mouse_update_time", ctypes.c_int64),
                ("accumulated_frames", ctypes.c_uint32),
                ("rects_coalesced", ctypes.c_int32),
                ("protected_content_masked_out", ctypes.c_int32),
                ("pointer_position", _DXGI_OUTDUPL_POINTER_POSITION),
                ("total_metadata_buffer_size", ctypes.c_uint32),
                ("pointer_shape_buffer_size", ctypes.c_uint32)]


class _D3D11_TEXTURE2D_DESC(ctypes.Structure):
    _fields_ = [("width", ctypes.c_uint32), ("height", ctypes.c_uint32),
                ("mip_levels", ctypes.c_uint32), ("array_size", ctypes.c_uint32),
                ("format", ctypes.c_uint32), ("sample_count", ctypes.c_uint32),
                ("sample_quality", ctypes.c_uint32), ("usage", ctypes.c_uint32),
                ("bind_flags", ctypes.c_uint32),
                ("cpu_access_flags", ctypes.c_uint32),
                ("misc_flags", ctypes.c_uint32)]


class _D3D11_MAPPED_SUBRESOURCE(ctypes.Structure):
    _fields_ = [("data", ctypes.c_void_p), ("row_pitch", ctypes.c_uint32),
                ("depth_pitch", ctypes.c_uint32)]


class _DxgiAccessLost(DxgiError):
    def __init__(self, phase: str = "AcquireNextFrame",
                 hr: int = -2005270490):  # 0x887A0026 come int32
        super().__init__(phase, hr,
                         "accesso alla duplicazione perso (cambio "
                         "risoluzione/modalita', desktop sicuro o "
                         "driver riavviato)")
        self.code = "dxgi_access_lost"


class _DxgiSession:
    """Duplicazione di un singolo output, con cache dell'ultimo frame.

    Desktop Duplication consegna un frame solo quando il desktop cambia:
    su timeout si riusa la cache (dichiarata con frame_cached/frame_age_ms).
    Il timeout stesso e' la prova che nulla e' cambiato (se la
    duplicazione muore arriva ACCESS_LOST, gestito dal chiamante):
    oltre MAX_DXGI_CACHE_AGE_S il contenuto e' servito come statico
    riverificato (``content_static``/``cache_revalidated``), mai come
    fresco e mai degradando a GDI a ogni frame.
    """

    def __init__(self, monitor: MonitorInfo):
        _require_windows("DXGI Desktop Duplication")
        self.monitor = monitor
        self._device: Optional[int] = None
        self._context: Optional[int] = None
        self._duplication: Optional[int] = None
        self._staging: Optional[int] = None
        self._staging_key: Optional[tuple[int, int, int]] = None
        self._cache: Optional[bytes] = None
        self._cache_at = 0.0
        self._cache_verified_at = 0.0
        self._last_protected = False
        self._content_version = 0
        self.width = monitor.width
        self.height = monitor.height
        self.format = DXGI_FORMAT_B8G8R8A8_UNORM
        # Come e' stato trovato l'output: "device_name" esatto oppure
        # "bounds" (ripiego da dichiarare in monitor_fallback).
        self.output_match: Optional[str] = None
        try:
            self._open()
        except Exception:
            self.close()
            raise

    @property
    def monitor_fallback(self) -> Optional[str]:
        if self.output_match == "bounds":
            return ("output DXGI trovato per bounds, non per device_name "
                    f"({self.monitor.device_name or self.monitor.number})")
        return None

    def session_key(self) -> tuple:
        """Chiave sessione: device + bounds + formato desktop."""
        device = (self.monitor.device_name
                  or f"#{self.monitor.number}").lower()
        return (device, self.monitor.left, self.monitor.top,
                self.monitor.width, self.monitor.height, self.format)

    # -- apertura ----------------------------------------------------------
    def _open(self) -> None:
        _ensure_dpi_awareness()
        _setup_win_prototypes()
        dxgi = _win_dll("dxgi")
        d3d11 = _win_dll("d3d11")
        factory = ctypes.c_void_p()
        iid = _GUID.parse(IID_IDXGI_FACTORY1)
        hr = dxgi.CreateDXGIFactory1(ctypes.byref(iid), ctypes.byref(factory))
        if hr < 0 or not factory.value:
            _com_release(factory.value)
            raise DxgiError("CreateDXGIFactory1", hr)
        try:
            adapter_ptr, output_ptr = self._find_output(factory.value)
        finally:
            _com_release(factory.value)
        try:
            device = ctypes.c_void_p()
            context = ctypes.c_void_p()
            feature_level = ctypes.c_uint32()
            hr = d3d11.D3D11CreateDevice(
                adapter_ptr, D3D_DRIVER_TYPE_UNKNOWN, None,
                D3D11_CREATE_DEVICE_BGRA_SUPPORT, None, 0, D3D11_SDK_VERSION,
                ctypes.byref(device), ctypes.byref(feature_level),
                ctypes.byref(context))
            if hr < 0 or not device.value or not context.value:
                _com_release(device.value)
                _com_release(context.value)
                raise DxgiError(
                    "D3D11CreateDevice", hr,
                    "device/context assenti nonostante HRESULT non negativo"
                    if hr >= 0 else "")
            self._device = int(device.value)
            self._context = int(context.value)
            output1 = _com_query_interface(output_ptr, IID_IDXGI_OUTPUT1)
            try:
                duplication = ctypes.c_void_p()
                hr = _com_call(
                    output1, VTABLE["output1_duplicate_output"],
                    [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)],
                    self._device, ctypes.byref(duplication))
                if hr < 0 or not duplication.value:
                    _com_release(duplication.value)
                    raise DxgiError("IDXGIOutput1::DuplicateOutput", hr)
                self._duplication = int(duplication.value)
            finally:
                _com_release(output1)
        finally:
            _com_release(output_ptr)
            _com_release(adapter_ptr)

        desc = _DXGI_OUTDUPL_DESC()
        # GetDesc e' void: nessun HRESULT da controllare.
        _com_call_void(self._duplication, VTABLE["duplication_get_desc"],
                       [ctypes.POINTER(_DXGI_OUTDUPL_DESC)], ctypes.byref(desc))
        # Rotation: 0 unspecified, 1 identity; 90/270 scambiano gli assi e
        # non vengono corretti qui: si degrada a GDI, che li gestisce.
        if desc.rotation not in (0, 1):
            raise CaptureUnavailable(
                f"monitor ruotato (rotation={desc.rotation}): uso GDI")
        self.format = int(desc.mode_desc.format)
        if self.format not in (DXGI_FORMAT_B8G8R8A8_UNORM,
                               DXGI_FORMAT_R8G8B8A8_UNORM):
            raise CaptureUnavailable(
                f"formato desktop DXGI {self.format} non gestito "
                "(HDR?): uso GDI")
        width, height = int(desc.mode_desc.width), int(desc.mode_desc.height)
        # Desc validata, non fidata: dimensioni assurde o diverse dal
        # monitor scelto significano lista monitor stantia o driver
        # incoerente; degradare a GDI dichiarato, mai allocare a fiducia.
        if not 1 <= width <= MAX_FRAME_DIMENSION \
                or not 1 <= height <= MAX_FRAME_DIMENSION \
                or width * height > MAX_FRAME_PIXELS:
            raise CaptureUnavailable(
                f"desc DXGI con dimensioni non plausibili: {width}x{height}; "
                "uso GDI")
        if (width, height) != (self.monitor.width, self.monitor.height):
            raise CaptureUnavailable(
                f"desc DXGI {width}x{height} diversa dal monitor "
                f"{self.monitor.width}x{self.monitor.height}: uso GDI")
        self.width, self.height = width, height

    def _find_output(self, factory: int) -> tuple[int, int]:
        """Trova (adapter, output) del monitor.

        Due passaggi: prima corrispondenza esatta per device_name, poi per
        bounds (dichiarata in ``output_match``/``monitor_fallback``). Un
        unico passaggio OR rischierebbe di duplicare il monitor sbagliato
        quando due output condividono gli stessi bounds (clone).
        Ogni interfaccia enumerata e non scelta viene rilasciata una
        volta, anche sui percorsi di errore.
        """
        for match_by_name in (True, False):
            if match_by_name and not self.monitor.device_name:
                continue
            adapter_index = 0
            while adapter_index <= 16:
                adapter = ctypes.c_void_p()
                hr = _com_call(factory, VTABLE["factory1_enum_adapters1"],
                               [ctypes.c_uint32,
                                ctypes.POINTER(ctypes.c_void_p)],
                               adapter_index, ctypes.byref(adapter))
                if hr < 0 or not adapter.value:
                    _com_release(adapter.value)
                    if (hr & 0xFFFFFFFF) != DXGI_ERROR_NOT_FOUND and hr < 0:
                        raise DxgiError("IDXGIFactory1::EnumAdapters1", hr)
                    break
                adapter_index += 1
                try:
                    output_index = 0
                    while output_index <= 16:
                        output = ctypes.c_void_p()
                        hr = _com_call(int(adapter.value),
                                       VTABLE["adapter_enum_outputs"],
                                       [ctypes.c_uint32,
                                        ctypes.POINTER(ctypes.c_void_p)],
                                       output_index, ctypes.byref(output))
                        if hr < 0 or not output.value:
                            _com_release(output.value)
                            if (hr & 0xFFFFFFFF) != DXGI_ERROR_NOT_FOUND \
                                    and hr < 0:
                                raise DxgiError(
                                    "IDXGIAdapter::EnumOutputs", hr)
                            break
                        output_index += 1
                        keep = False
                        try:
                            desc = _DXGI_OUTPUT_DESC()
                            # IDXGIOutput::GetDesc e' void.
                            _com_call_void(int(output.value),
                                           VTABLE["output_get_desc"],
                                           [ctypes.POINTER(_DXGI_OUTPUT_DESC)],
                                           ctypes.byref(desc))
                            if not desc.attached_to_desktop:
                                continue
                            rect = desc.desktop_coordinates
                            if match_by_name:
                                matched = (
                                    _wide_str(desc.device_name).lower()
                                    == str(self.monitor.device_name).lower())
                            else:
                                matched = (
                                    rect.left == self.monitor.left
                                    and rect.top == self.monitor.top
                                    and rect.right - rect.left
                                    == self.monitor.width
                                    and rect.bottom - rect.top
                                    == self.monitor.height)
                            if matched:
                                self.output_match = (
                                    "device_name" if match_by_name
                                    else "bounds")
                                keep = True
                                # Adapter/output vivi per il chiamante,
                                # che li rilascia una volta sola.
                                return int(adapter.value), int(output.value)
                        finally:
                            if not keep:
                                _com_release(output.value)
                except BaseException:
                    _com_release(adapter.value)
                    raise
                _com_release(adapter.value)
        raise CaptureUnavailable(
            "output DXGI non trovato per "
            f"{self.monitor.device_name or self.monitor.number} "
            f"(bounds {self.monitor.left},{self.monitor.top} "
            f"{self.monitor.width}x{self.monitor.height})")

    # -- acquisizione --------------------------------------------------------
    def _cache_age_s(self, now: Optional[float] = None) -> Optional[float]:
        if self._cache is None:
            return None
        moment = time.monotonic() if now is None else now
        return max(0.0, moment - self._cache_at)

    def _cached_meta(self, accumulated: int,
                     protected: Optional[bool] = None,
                     evidence: str = "dxgi_acquire_timeout_no_change"
                     ) -> dict[str, Any]:
        now = time.monotonic()
        age = self._cache_age_s(now) or 0.0
        static = age > MAX_DXGI_CACHE_AGE_S
        # Ogni serve cached E' una riverifica fatta ora: siamo qui da
        # un timeout AcquireNextFrame (o frame solo-puntatore) di una
        # duplicazione viva, cioe' il desktop non e' cambiato (morta
        # darebbe ACCESS_LOST). La vecchia riverifica "una volta ogni
        # 3 s" lasciava cache_revalidated=False su frame statici sani
        # (audit v48: eta' 19.908 ms letta come stale). Eta' vera del
        # contenuto sempre dichiarata a parte.
        self._cache_verified_at = now
        meta = {
            "frame_cached": True,
            "frame_age_ms": round(age * 1000, 2),
            "content_static": static,
            "cache_revalidated": True,
            "cache_verified_age_ms": 0.0,
            "protected_content_masked": (
                self._last_protected if protected is None else protected),
            "content_version": self._content_version,
            "accumulated_frames": int(accumulated),
            "dirty_rect_count": 0,
            "dirty_area_pixels": 0,
            "presented_at": now,
            "monitor_fallback": self.monitor_fallback,
        }
        meta.update(frame_freshness(
            True, meta["frame_age_ms"], static, True, 0.0, evidence))
        return meta

    def acquire(self, timeout_ms: int) -> tuple[bytes, dict[str, Any]]:
        assert self._duplication and self._context and self._device
        deadline = time.monotonic() + timeout_ms / 1000.0
        while True:
            remaining = int((deadline - time.monotonic()) * 1000)
            wait_ms = max(0, min(remaining, 50))
            frame_info = _DXGI_OUTDUPL_FRAME_INFO()
            resource = ctypes.c_void_p()
            hr = _com_call(
                self._duplication, VTABLE["duplication_acquire_next_frame"],
                [ctypes.c_uint32, ctypes.POINTER(_DXGI_OUTDUPL_FRAME_INFO),
                 ctypes.POINTER(ctypes.c_void_p)],
                wait_ms, ctypes.byref(frame_info), ctypes.byref(resource))
            code = hr & 0xFFFFFFFF
            if code == DXGI_ERROR_WAIT_TIMEOUT:
                _com_release(resource.value)
                if self._cache is not None:
                    # Nessun frame nuovo = desktop invariato (la
                    # duplicazione e' viva: morta darebbe ACCESS_LOST).
                    # Servire la cache dichiarata, anche oltre i 3 s:
                    # degradare a GDI qui rendeva il fallback
                    # permanente su schermo fermo (batteria v32).
                    return self._cache, self._cached_meta(0)  # type: ignore[return-value]
                if time.monotonic() >= deadline:
                    raise CaptureTimeout(
                        "DXGI: nessun frame entro il timeout e cache vuota")
                # Cache vuota: attendi la deadline sperando in un
                # primo frame.
                continue
            if code == DXGI_ERROR_ACCESS_LOST:
                _com_release(resource.value)
                raise _DxgiAccessLost("AcquireNextFrame", hr)
            if hr < 0 or not resource.value:
                _com_release(resource.value)
                raise DxgiError("AcquireNextFrame", hr)
            acquired_at = time.monotonic()
            self._last_protected = bool(
                frame_info.protected_content_masked_out)
            # Da qui ReleaseFrame va chiamato sempre, e il suo HRESULT
            # va controllato: un fallimento non deve ne' mascherare un
            # errore di copia ne' far committare la cache come sana.
            primary: Optional[BaseException] = None
            fresh_data: Optional[bytes] = None
            dirty_count: Optional[int] = None
            dirty_area: Optional[int] = None
            cached_result: Optional[tuple[bytes, dict[str, Any]]] = None
            try:
                if (frame_info.accumulated_frames == 0
                        or frame_info.last_present_time == 0) \
                        and self._cache is not None:
                    # LastPresentTime==0: immagine non aggiornata
                    # (solo puntatore), mai frame fresco.
                    # Solo aggiornamento puntatore: immagine invariata,
                    # anche se il contenuto e' fermo da oltre 3 s.
                    cached_result = (self._cache, self._cached_meta(
                        0, bool(frame_info.protected_content_masked_out),
                        evidence="dxgi_pointer_only_frame"))
                else:
                    dirty_count, dirty_area = self._dirty_rect_stats()
                    fresh_data = self._copy_to_cpu(int(resource.value))
            except BaseException as exc:  # rilascia comunque, poi rilancia
                primary = exc
            _com_release(resource.value)
            release_error: Optional[CaptureError] = None
            try:
                release_hr = _com_call(
                    self._duplication,
                    VTABLE["duplication_release_frame"], [])
            except Exception as exc:
                release_error = CaptureError(
                    f"ReleaseFrame non eseguibile: {exc}",
                    "dxgi_error", phase="ReleaseFrame")
            else:
                if release_hr < 0:
                    if (release_hr & 0xFFFFFFFF) == DXGI_ERROR_ACCESS_LOST:
                        release_error = _DxgiAccessLost(
                            "ReleaseFrame", release_hr)
                    else:
                        release_error = DxgiError(
                            "ReleaseFrame", release_hr)
            if release_error is not None:
                if primary is None:
                    raise release_error
                primary.add_note(
                    f"anche ReleaseFrame fallita: {release_error}")
                raise primary
            if primary is not None:
                raise primary
            if cached_result is not None:
                return cached_result
            assert fresh_data is not None
            self._cache = fresh_data
            self._cache_at = acquired_at
            self._cache_verified_at = acquired_at
            self._content_version += 1
            return fresh_data, {
                "frame_cached": False,
                "frame_age_ms": 0.0,
                "content_static": False,
                "cache_revalidated": False,
                "cache_verified_age_ms": 0.0,
                "frame_freshness": "fresh",
                "content_stale": False,
                "static_verified": False,
                "freshness_evidence": "dxgi_frame_acquisito_ora",
                "protected_content_masked": bool(
                    frame_info.protected_content_masked_out),
                "content_version": self._content_version,
                "accumulated_frames": int(frame_info.accumulated_frames),
                "last_present_time": int(frame_info.last_present_time),
                "last_mouse_update_time": int(
                    frame_info.last_mouse_update_time),
                "dirty_rect_count": dirty_count,
                "dirty_area_pixels": dirty_area,
                "presented_at": acquired_at,
                "monitor_fallback": self.monitor_fallback,
            }

    def _dirty_rect_stats(self) -> tuple[Optional[int], Optional[int]]:
        """GetFrameDirtyRects (slot 9): conteggio/area, best-effort.

        Protocollo a due chiamate: la prima (buffer nullo o troppo
        piccolo) ritorna DXGI_ERROR_MORE_DATA con i byte richiesti in
        ``needed``; si rialloca e si richiama finche' basta (i dirty
        rect possono crescere tra una chiamata e l'altra).
        """
        try:
            size = 0
            for _attempt in range(4):
                needed = ctypes.c_uint32()
                buffer = (ctypes.create_string_buffer(size)
                          if size else None)
                hr = _com_call(
                    self._duplication,
                    VTABLE["duplication_get_frame_dirty_rects"],
                               [ctypes.c_uint32, ctypes.c_void_p,
                                ctypes.POINTER(ctypes.c_uint32)],
                               size, buffer, ctypes.byref(needed))
                needed_bytes = int(needed.value)
                if hr >= 0:
                    if needed_bytes == 0:
                        return 0, 0
                    if buffer is None or needed_bytes > size \
                            or needed_bytes % 16:
                        return None, None
                    count = needed_bytes // 16
                    area = 0
                    for index in range(count):
                        left, top, right, bottom = struct.unpack_from(
                            "<iiii", buffer.raw, index * 16)
                        # Clamp ai bounds del frame: un rect assurdo
                        # non deve gonfiare l'area dichiarata.
                        left = min(max(left, 0), self.width)
                        right = min(max(right, 0), self.width)
                        top = min(max(top, 0), self.height)
                        bottom = min(max(bottom, 0), self.height)
                        area += max(0, right - left) * max(0, bottom - top)
                    return count, area
                if (hr & 0xFFFFFFFF) != DXGI_ERROR_MORE_DATA:
                    return None, None
                if needed_bytes <= size \
                        or needed_bytes > 16 * 1024 * 1024:
                    return None, None
                size = needed_bytes
            return None, None
        except Exception:
            return None, None

    def _copy_to_cpu(self, resource: int) -> bytes:
        texture = _com_query_interface(resource, IID_ID3D11_TEXTURE2D)
        try:
            desc = _D3D11_TEXTURE2D_DESC()
            # ID3D11Texture2D::GetDesc e' void.
            _com_call_void(texture, VTABLE["texture2d_get_desc"],
                           [ctypes.POINTER(_D3D11_TEXTURE2D_DESC)],
                           ctypes.byref(desc))
            width, height, fmt = (int(desc.width), int(desc.height),
                                  int(desc.format))
            if fmt not in (DXGI_FORMAT_B8G8R8A8_UNORM,
                           DXGI_FORMAT_R8G8B8A8_UNORM):
                raise CaptureUnavailable(
                    f"formato texture DXGI {fmt} non gestito: uso GDI")
            if not 1 <= width <= MAX_FRAME_DIMENSION \
                    or not 1 <= height <= MAX_FRAME_DIMENSION \
                    or width * height > MAX_FRAME_PIXELS \
                    or desc.mip_levels < 1 or desc.array_size < 1:
                raise CaptureUnavailable(
                    f"desc texture DXGI non plausibile: {width}x{height} "
                    f"mip={desc.mip_levels} array={desc.array_size}; uso GDI")
            if (width, height) != (self.monitor.width, self.monitor.height):
                raise CaptureUnavailable(
                    f"texture DXGI {width}x{height} diversa dal monitor "
                    f"{self.monitor.width}x{self.monitor.height} "
                    "(cambio modalita'?): uso GDI")
            self.width, self.height, self.format = width, height, fmt
            staging = self._ensure_staging(width, height, fmt)
            # CopyResource e' void (slot 47, non 45=RSSetScissorRects).
            _com_call_void(self._context, VTABLE["context_copy_resource"],
                           [ctypes.c_void_p, ctypes.c_void_p],
                           staging, texture)
            mapped = _D3D11_MAPPED_SUBRESOURCE()
            hr = _com_call(
                self._context, VTABLE["context_map"],
                [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32,
                 ctypes.c_uint32, ctypes.POINTER(_D3D11_MAPPED_SUBRESOURCE)],
                staging, 0, D3D11_MAP_READ, 0, ctypes.byref(mapped))
            if hr < 0 or not mapped.data:
                raise DxgiError("ID3D11DeviceContext::Map", hr)
            try:
                pitch = int(mapped.row_pitch)
                # Valida il pitch PRIMA di leggere: unpack_mapped_rows
                # rifiuta pitch < riga utile o assurdi.
                if pitch < width * 4 or pitch > width * 4 + 1_048_576:
                    raise CaptureError(
                        f"row pitch DXGI non plausibile: {pitch} "
                        f"per riga da {width * 4}",
                        "dxgi_error", phase="Map")
                # Vista sulla memoria mappata, niente string_at
                # intermedio: unpack copia solo le righe utili in
                # bytes owned (con pitch padding si risparmia una
                # copia dell'intero frame). La vista muore qui,
                # prima dell'Unmap nel finally.
                needed = pitch * (height - 1) + width * 4
                mapped_view = (ctypes.c_char * needed).from_address(
                    int(mapped.data))
                try:
                    data = unpack_mapped_rows(
                        memoryview(mapped_view), width, height, pitch)
                finally:
                    del mapped_view
            finally:
                # Unmap e' void.
                _com_call_void(self._context, VTABLE["context_unmap"],
                               [ctypes.c_void_p, ctypes.c_uint32],
                               staging, 0)
            if fmt == DXGI_FORMAT_R8G8B8A8_UNORM:
                data = _swap_rb(data)
            return data
        finally:
            _com_release(texture)

    def _ensure_staging(self, width: int, height: int, fmt: int) -> int:
        key = (width, height, fmt)
        if self._staging is not None and self._staging_key == key:
            return self._staging
        _com_release(self._staging)
        self._staging = None
        self._staging_key = None
        desc = _D3D11_TEXTURE2D_DESC()
        desc.width, desc.height = width, height
        desc.mip_levels, desc.array_size = 1, 1
        desc.format = fmt
        desc.sample_count, desc.sample_quality = 1, 0
        desc.usage = D3D11_USAGE_STAGING
        desc.bind_flags = 0
        desc.cpu_access_flags = D3D11_CPU_ACCESS_READ
        desc.misc_flags = 0
        staging = ctypes.c_void_p()
        hr = _com_call(
            self._device, VTABLE["device_create_texture2d"],
            [ctypes.POINTER(_D3D11_TEXTURE2D_DESC), ctypes.c_void_p,
             ctypes.POINTER(ctypes.c_void_p)],
            ctypes.byref(desc), None, ctypes.byref(staging))
        if hr < 0 or not staging.value:
            _com_release(staging.value)
            raise DxgiError("ID3D11Device::CreateTexture2D (staging)", hr)
        self._staging = int(staging.value)
        self._staging_key = key
        return self._staging

    def close(self) -> None:
        staging, duplication = self._staging, self._duplication
        context, device = self._context, self._device
        self._staging = self._duplication = None
        self._context = self._device = None
        self._staging_key = None
        self._cache = None
        _com_release(staging)
        _com_release(duplication)
        _com_release(context)
        _com_release(device)


# ---------------------------------------------------------------------------
# Motore Linux (solo sviluppo/test): Pillow/X11, mai frame inventati
# ---------------------------------------------------------------------------

def _capture_linux(request: CaptureRequest) -> RawFrame:
    if request.monitor not in {"1", "primary", "all"}:
        raise CaptureUnavailable(
            f"Monitor {request.monitor} non disponibile in questo ambiente Linux")
    display = os.environ.get("DISPLAY", "")
    if not display:
        raise CaptureUnavailable("nessun DISPLAY: cattura Linux non disponibile")
    try:
        from PIL import Image, ImageGrab
    except ImportError as exc:
        raise CaptureUnavailable(f"Pillow non disponibile: {exc}") from exc
    image = ImageGrab.grab(xdisplay=display).convert("RGBA")
    red, green, blue, alpha = image.split()
    bgra = Image.merge("RGBA", (blue, green, red, alpha)).tobytes()
    return RawFrame(
        bgra=bgra, width=image.width, height=image.height, left=0, top=0,
        engine=ENGINE_LINUX, primary=True, cursor_drawn=False,
        extra={"cursor_note": "cursore non disponibile nel percorso Linux"},
    )


# ---------------------------------------------------------------------------
# Stato worker: sessioni DXGI persistenti + selezione motore con fallback
# ---------------------------------------------------------------------------

RawProvider = Callable[[CaptureRequest], RawFrame]


def _monitor_session_prefix(monitor: MonitorInfo) -> tuple:
    """Prefisso chiave sessione: device + bounds (il formato, noto solo
    dopo l'apertura, completa la chiave in _DxgiSession.session_key)."""
    device = (monitor.device_name or f"#{monitor.number}").lower()
    return (device, monitor.left, monitor.top,
            monitor.width, monitor.height)


def _sprite_stable_hash(sprite: Optional[CursorSprite]) -> Optional[bytes]:
    """Hash stabile del contenuto sprite, mai id().

    id() cambia a ogni estrazione (cache sempre fredda) e puo' essere
    riusato da un oggetto diverso dopo il GC (cache calda sbagliata).
    Il digest del contenuto distingue davvero due cursori diversi e
    riconosce lo stesso cursore ri-estratto.
    """
    if sprite is None:
        return None
    digest = hashlib.blake2b(digest_size=16)
    digest.update(sprite.kind.encode("ascii", "replace"))
    digest.update(struct.pack(
        "<iiii", sprite.width, sprite.height,
        sprite.hotspot_x, sprite.hotspot_y))
    digest.update(sprite.pixels)
    digest.update(sprite.and_mask)
    digest.update(sprite.xor_mask)
    return digest.digest()


class WorkerState:
    """Vive nel processo worker; tiene sessioni DXGI e cache tra le richieste."""

    def __init__(self, raw_provider: Optional[RawProvider] = None):
        self._raw_provider = raw_provider
        # Chiave: (device, left, top, width, height, formato desktop).
        self._sessions: dict[tuple, _DxgiSession] = {}
        self.dxgi_active = False
        self.last_engine: Optional[str] = None
        self.last_error: Optional[str] = None
        # Cache JPEG processati LRU limitata: stream + crop + screenshot
        # + secondo monitor si alternano senza buttarsi fuori a vicenda
        # (prima una sola voce). _processed_b64_cache tiene la stringa
        # base64 per la pipe: su desktop statico non si ri-codifica lo
        # stesso JPEG a ogni frame. Evizione sempre in coppia.
        self._processed_cache: OrderedDict[tuple, CaptureResult] = \
            OrderedDict()
        self._processed_b64_cache: OrderedDict[tuple, str] = OrderedDict()

    def close(self) -> None:
        self.close_sessions()

    def close_sessions(self) -> None:
        for session in self._sessions.values():
            session.close()
        self._sessions.clear()
        self._processed_cache.clear()
        self._processed_b64_cache.clear()

    # -- cache JPEG processati (LRU, vedi __init__) --------------------
    _PROCESSED_CACHE_MAX = 4

    def _processed_cache_get(
            self, key: tuple) -> Optional[tuple[CaptureResult, str]]:
        result = self._processed_cache.get(key)
        if result is None:
            return None
        self._processed_cache.move_to_end(key)
        encoded = self._processed_b64_cache.get(key)
        if encoded is None:
            encoded = base64.b64encode(result.jpeg).decode("ascii")
            self._processed_b64_cache[key] = encoded
        else:
            self._processed_b64_cache.move_to_end(key)
        return result, encoded

    def _processed_cache_put(self, key: tuple,
                             result: CaptureResult) -> str:
        encoded = base64.b64encode(result.jpeg).decode("ascii")
        self._processed_cache[key] = result
        self._processed_cache.move_to_end(key)
        self._processed_b64_cache[key] = encoded
        self._processed_b64_cache.move_to_end(key)
        while len(self._processed_cache) > self._PROCESSED_CACHE_MAX:
            evicted, _ = self._processed_cache.popitem(last=False)
            self._processed_b64_cache.pop(evicted, None)
        return encoded

    def capture_raw(self, request: CaptureRequest) -> RawFrame:
        if self._raw_provider is not None:
            return self._raw_provider(request)
        errors: list[str] = []
        diagnostics: list[dict[str, Any]] = []
        for engine in engine_order(request.engine, request.allow_fallback,
                                   sys.platform):
            try:
                if engine == ENGINE_DXGI:
                    raw = self._capture_dxgi(request)
                elif engine == ENGINE_GDI:
                    raw = _capture_gdi(request, list_monitors())
                else:
                    raw = _capture_linux(request)
                if request.force_fresh:
                    raw = self._force_fresh_if_static(request, raw)
                if errors:
                    raw.extra["fallback_errors"] = errors
                    raw.extra["fallback_diagnostics"] = diagnostics
                    raw.extra["fallback_used"] = True
                    raw.extra["fallback_reason"] = " | ".join(errors)[:500]
                self.last_engine = raw.engine
                if raw.engine == ENGINE_DXGI:
                    self.dxgi_active = True
                return raw
            except Exception as exc:
                errors.append(f"{engine}: {exc}")
                if isinstance(exc, CaptureError):
                    diagnostics.append({"engine": engine,
                                        **exc.diagnostic()})
                else:
                    diagnostics.append({"engine": engine,
                                        "code": "internal",
                                        "message": f"{type(exc).__name__}: {exc}"})
                self.last_error = errors[-1]
                # Niente close_sessions() qui: chiude solo la sessione
                # fallita _acquire_monitor, le altre (monitor sani in
                # modalita' "all") restano vive con la loro cache.
        raise CaptureError(
            "Cattura non riuscita. " + " | ".join(errors))

    def _force_fresh_if_static(self, request: CaptureRequest,
                               raw: RawFrame) -> RawFrame:
        """force_fresh one-shot: pixel GDI freschi al posto di un frame
        DXGI statico riverificato oltre soglia, dichiarato e mai
        spacciato per fallback; lo stream normale non passa di qui."""
        raw.extra.setdefault("force_fresh_requested", True)
        age = raw.frame_age_ms
        if not (raw.frame_cached and isinstance(age, (int, float))
                and age > MAX_DXGI_CACHE_AGE_S * 1000):
            raw.extra.setdefault("force_fresh_used", False)
            return raw
        if not IS_WINDOWS:
            raw.extra["force_fresh_used"] = False
            raw.extra["force_fresh_error"] = (
                "force_fresh GDI disponibile solo su Windows: "
                "resta il frame statico verificato")
            return raw
        try:
            fresh = _capture_gdi(request, list_monitors())
        except Exception as exc:
            raw.extra["force_fresh_used"] = False
            raw.extra["force_fresh_error"] = (
                f"GDI fresco non riuscito ({exc}): resta il frame "
                "DXGI statico verificato")[:500]
            return raw
        fresh.extra.update({
            "force_fresh_requested": True,
            "force_fresh_used": True,
            "force_fresh_reason": (
                f"pixel freschi GDI su richiesta: DXGI statico "
                f"verificato, eta' contenuto {age:.0f} ms"),
            "dxgi_frame_age_ms": age,
            "dxgi_content_static": bool(
                raw.extra.get("content_static")),
            "dxgi_cache_revalidated": bool(
                raw.extra.get("cache_revalidated")),
            "dxgi_freshness_evidence": raw.extra.get(
                "freshness_evidence"),
            # Richiesto esplicitamente: NON e' un fallback DXGI.
            "fallback_used": False,
        })
        return fresh

    def _session_for(self, monitor: MonitorInfo) -> _DxgiSession:
        prefix = _monitor_session_prefix(monitor)
        for key, session in list(self._sessions.items()):
            if key[:5] == prefix:
                session.monitor = monitor
                return session
            if key[0] == prefix[0]:
                # Stesso device, bounds cambiati (risoluzione/posizione):
                # la vecchia sessione e' stantia, chiudila e ricreala.
                del self._sessions[key]
                session.close()
        session = _DxgiSession(monitor)
        self._sessions[session.session_key()] = session
        return session

    def _drop_session(self, monitor: MonitorInfo) -> None:
        """Chiude solo la sessione di questo monitor, non le altre."""
        prefix = _monitor_session_prefix(monitor)
        for key, session in list(self._sessions.items()):
            if key[:5] == prefix or key[0] == prefix[0]:
                del self._sessions[key]
                session.close()

    def _acquire_monitor(
        self, monitor: MonitorInfo, request: CaptureRequest
    ) -> tuple[bytes, dict[str, Any], _DxgiSession]:
        # Un ACCESS_LOST (cambio modalita') si cura ricreando la sessione
        # una volta; il secondo fallimento degrada a GDI dal chiamante.
        # Qualunque altro fallimento chiude solo questa sessione: una
        # sessione guasta non va riusata, ma quelle degli altri monitor
        # non hanno colpa.
        for attempt in range(2):
            session = self._session_for(monitor)
            try:
                data, meta = session.acquire(request.acquire_timeout_ms)
                # Il formato puo' essere cambiato in acquisizione:
                # riallinea la chiave (bounds/formato) della sessione.
                current_key = session.session_key()
                for key, value in list(self._sessions.items()):
                    if value is session and key != current_key:
                        del self._sessions[key]
                        self._sessions[current_key] = session
                return data, meta, session
            except _DxgiAccessLost:
                self._drop_session(monitor)
                if attempt == 1:
                    raise
            except CaptureError as exc:
                # Timeout con cache vuota (desktop fermo al primo
                # frame) non e' una sessione guasta: buttarla a ogni
                # richiesta impediva alla cache di nascere e forzava
                # GDI per sempre. Gli altri errori la chiudono.
                if exc.code not in ("capture_timeout", "dxgi_cache_stale"):
                    self._drop_session(monitor)
                raise
            except BaseException:
                self._drop_session(monitor)
                raise
        raise AssertionError("irraggiungibile")

    def _capture_dxgi(self, request: CaptureRequest) -> RawFrame:
        monitors = list_monitors()
        bounds, selected, monitor_fallback = _resolve_bounds(
            request.monitor, monitors)
        sprite = None
        cursor_position = None
        if request.include_cursor:
            sprite, cursor_position = _extract_cursor_sprite()

        if request.monitor == "all":
            parts = []
            metas = []
            for monitor in monitors:
                data, meta, session = self._acquire_monitor(monitor, request)
                parts.append((data, session.width, session.height,
                              monitor.left, monitor.top))
                metas.append(meta)
            fallbacks = [str(m["monitor_fallback"]) for m in metas
                         if m.get("monitor_fallback")]
            dirty_counts = [m.get("dirty_rect_count") for m in metas]
            dirty_areas = [m.get("dirty_area_pixels") for m in metas]
            return RawFrame(
                bgra=stitch_bgra(parts, bounds),
                width=bounds.width, height=bounds.height,
                left=bounds.x, top=bounds.y, engine=ENGINE_DXGI,
                monitors=tuple(monitors), cursor_sprite=sprite,
                cursor_position=cursor_position,
                # Cached solo se TUTTI i monitor sono cached: se uno e'
                # nuovo, il contenuto complessivo e' cambiato.
                frame_cached=all(bool(m["frame_cached"]) for m in metas),
                frame_age_ms=max(
                    (float(m["frame_age_ms"] or 0.0) for m in metas),
                    default=0.0),
                protected_content_masked=any(
                    bool(m["protected_content_masked"]) for m in metas),
                # Tupla per-monitor: distingue quale monitor e' cambiato
                # (max() perdeva i cambiamenti dei monitor "indietro").
                content_version=tuple(
                    m.get("content_version") for m in metas),
                accumulated_frames=sum(
                    int(m.get("accumulated_frames") or 0) for m in metas),
                dirty_rect_count=(
                    sum(int(c) for c in dirty_counts)
                    if all(c is not None for c in dirty_counts) else None),
                dirty_area_pixels=(
                    sum(int(a) for a in dirty_areas)
                    if all(a is not None for a in dirty_areas) else None),
                presented_at=min(
                    (float(m.get("presented_at") or time.monotonic())
                     for m in metas), default=time.monotonic()),
                extra={"monitor_fallback": (
                    "; ".join(fallbacks) if fallbacks else None),
                    # Statico solo se TUTTI i monitor sono fermi oltre
                    # soglia; riverificato se almeno uno lo e' stato ora.
                    "content_static": all(
                        bool(m.get("content_static")) for m in metas),
                    # Riverificato solo se OGNI monitor cached lo e'
                    # stato ora; un monitor fresco non ha bisogno di
                    # riverifica e non deve farla risultare falsa.
                    "cache_revalidated": all(
                        bool(m.get("cache_revalidated"))
                        for m in metas if m.get("frame_cached")),
                    "cache_verified_age_ms": max(
                        (float(m["cache_verified_age_ms"])
                         for m in metas
                         if m.get("frame_cached")
                         and m.get("cache_verified_age_ms") is not None),
                        default=None),
                    "freshness_evidence": ";".join(sorted({
                        str(m.get("freshness_evidence"))
                        for m in metas
                        if m.get("freshness_evidence")})) or None},
            )

        assert selected is not None
        data, meta, session = self._acquire_monitor(selected, request)
        return RawFrame(
            bgra=data, width=session.width, height=session.height,
            left=selected.left, top=selected.top, engine=ENGINE_DXGI,
            device_name=selected.device_name, primary=selected.primary,
            monitors=tuple(monitors), cursor_sprite=sprite,
            cursor_position=cursor_position,
            frame_cached=bool(meta["frame_cached"]),
            frame_age_ms=meta["frame_age_ms"],
            protected_content_masked=bool(meta["protected_content_masked"]),
            content_version=meta.get("content_version"),
            accumulated_frames=meta.get("accumulated_frames"),
            dirty_rect_count=meta.get("dirty_rect_count"),
            dirty_area_pixels=meta.get("dirty_area_pixels"),
            presented_at=float(meta.get("presented_at")
                               or time.monotonic()),
            extra={"monitor_fallback": (
                monitor_fallback or meta.get("monitor_fallback")),
                "content_static": bool(meta.get("content_static")),
                "cache_revalidated": bool(meta.get("cache_revalidated")),
                "cache_verified_age_ms": meta.get(
                    "cache_verified_age_ms"),
                "freshness_evidence": meta.get("freshness_evidence")},
        )


def handle_request(
    payload: Any, state: Optional[WorkerState] = None
) -> dict[str, Any]:
    """Una richiesta JSON -> una risposta JSON. Non solleva mai: gli errori
    sono strutturati, cosi' il worker resta vivo per la richiesta dopo.

    Se la richiesta porta ``request_id``/``attempt`` la risposta li
    riecheggia: il servizio puo' verificare che la risposta sia quella
    della richiesta corrente e non una riga desincronizzata.
    """
    state = state or WorkerState()
    request_id = payload.get("request_id") if isinstance(payload, dict) \
        else None
    attempt = payload.get("attempt") if isinstance(payload, dict) else None

    def respond(response: dict[str, Any]) -> dict[str, Any]:
        if request_id is not None:
            response["request_id"] = request_id
        if attempt is not None:
            response["attempt"] = attempt
        return response

    try:
        if isinstance(payload, dict) and payload.get("command") == "capabilities":
            return respond({"ok": True,
                            "capabilities": capture_capabilities(state=state)})
        if isinstance(payload, dict) and payload.get("command") == "monitors":
            return respond({"ok": True,
                            "monitors": [m.as_dict()
                                         for m in list_monitors()]})
        started = time.monotonic()
        request = CaptureRequest.from_dict(payload)
        raw = state.capture_raw(request)
        cache_key = None
        if raw.content_version is not None:
            # Chiave interamente hashabile: region come tupla (il dict
            # as_dict() rendeva la chiave non hashabile), sprite per
            # hash stabile del contenuto (mai id()).
            region_key = ((request.region.x, request.region.y,
                           request.region.width, request.region.height)
                          if request.region is not None else None)
            version_key = (raw.content_version
                           if isinstance(raw.content_version, tuple)
                           else (raw.content_version,))
            cache_key = (raw.engine, version_key, raw.left, raw.top,
                         raw.width, raw.height,
                         tuple(raw.cursor_position)
                         if raw.cursor_position else None,
                         _sprite_stable_hash(raw.cursor_sprite)
                         if request.include_cursor else None,
                         bool(raw.cursor_drawn),
                         bool(raw.protected_content_masked),
                         request.monitor, region_key,
                         request.max_width, request.quality,
                         request.include_cursor,
                         bool(request.force_fresh))
            if raw.frame_cached:
                hit = state._processed_cache_get(cache_key)
                if hit is not None:
                    cached, cached_b64 = hit
                    now = time.monotonic()
                    present_age_ms = round(
                        max(0.0, now - raw.presented_at) * 1000, 2)
                    info = dict(cached.info)
                    # Freschezza dal raw CORRENTE, mai dal JPEG
                    # processato in cache: li' content_static/
                    # cache_revalidated restavano False congelati dal
                    # frame fresco e un desktop fermo da 19,9 s
                    # risultava stale senza evidenza (audit v48).
                    info.update({
                        "frame_cached": True,
                        "frame_age_ms": raw.frame_age_ms,
                        "content_static": bool(
                            raw.extra.get("content_static")),
                        "cache_revalidated": bool(
                            raw.extra.get("cache_revalidated")),
                        "cache_verified_age_ms": raw.extra.get(
                            "cache_verified_age_ms"),
                        "freshness_evidence": raw.extra.get(
                            "freshness_evidence"),
                        "force_fresh_requested": bool(
                            request.force_fresh),
                        "force_fresh_used": bool(
                            raw.extra.get("force_fresh_used")),
                        **frame_freshness(
                            True, raw.frame_age_ms,
                            raw.extra.get("content_static"),
                            raw.extra.get("cache_revalidated"),
                            raw.extra.get("cache_verified_age_ms"),
                            raw.extra.get("freshness_evidence")),
                        "content_age_ms": (
                            round(raw.frame_age_ms + present_age_ms, 2)
                            if raw.frame_age_ms is not None else None),
                        "present_age_ms": present_age_ms,
                        "jpeg_cached": True,
                        "elapsed_ms": round(
                            (now - started) * 1000, 2),
                        "latency_ms": round(
                            (now - started) * 1000, 2)})
                    return respond({
                        "ok": True,
                        "image_base64": cached_b64,
                        "info": info})
        result = process_raw_frame(raw, request)
        result.info["jpeg_cached"] = False
        if cache_key is not None:
            # Anche il frame fresco si memorizza: la prossima richiesta
            # cached con la stessa chiave riusa JPEG e base64.
            encoded = state._processed_cache_put(cache_key, result)
        else:
            encoded = base64.b64encode(result.jpeg).decode("ascii")
        result.info["capture_mode"] = "worker"
        return respond({
            "ok": True,
            "image_base64": encoded,
            "info": result.info,
        })
    except CaptureError as exc:
        return respond({"ok": False,
                        "error": {"code": exc.code, "message": str(exc),
                                  **({"phase": exc.phase}
                                     if exc.phase else {})}})
    except Exception as exc:  # il worker non deve morire per una richiesta
        return respond({"ok": False,
                        "error": {"code": "internal", "message": f"{type(exc).__name__}: {exc}"}})


def capture_once(
    monitor: str = "1", region: Any = None,
    max_width: Optional[int] = DEFAULT_MAX_WIDTH,
    quality: int = DEFAULT_JPEG_QUALITY, include_cursor: bool = True,
    engine: str = ENGINE_AUTO, allow_fallback: bool = True,
    state: Optional[WorkerState] = None,
) -> CaptureResult:
    """Cattura in-process (niente isolamento worker). Preferire
    CaptureService nell'agente: un hang DXGI qui bloccherebbe il chiamante."""
    request = CaptureRequest(
        monitor=monitor, region=parse_region(region), max_width=max_width,
        quality=quality, include_cursor=include_cursor, engine=engine,
        allow_fallback=allow_fallback)
    state = state or WorkerState()
    result = process_raw_frame(state.capture_raw(request), request)
    result.info["capture_mode"] = "in-process"
    return result


# ---------------------------------------------------------------------------
# Capabilities oneste
# ---------------------------------------------------------------------------

def capture_capabilities(
    probe_wgc: bool = False, state: Optional[WorkerState] = None
) -> dict[str, Any]:
    """Dichiara cosa e' attivo davvero, non cosa si spera.

    - ``dxgi_active``: True solo dopo un frame DXGI riuscito in questo
      processo/servizio; ``dxgi_available`` resta None finche' non provato
      (le DLL presenti non provano che la duplicazione funzioni).
    - ``wgc_active``: sempre False, WGC non e' implementata.
      ``wgc_available``: presenza del tipo WinRT se rilevata, else None.
    """
    windows_build = None
    if IS_WINDOWS:
        try:
            windows_build = int(sys.getwindowsversion().build)
        except Exception:
            windows_build = None
    dxgi_active = bool(state and state.dxgi_active)
    return {
        "platform": sys.platform,
        "windows_build": windows_build,
        "engine_preferred": ENGINE_DXGI if IS_WINDOWS else ENGINE_LINUX,
        "engine": (state.last_engine if state and state.last_engine
                   else (ENGINE_DXGI if IS_WINDOWS else ENGINE_LINUX)),
        "engines": ([ENGINE_DXGI, ENGINE_GDI] if IS_WINDOWS else [ENGINE_LINUX]),
        "dxgi_libraries_present": _dxgi_libraries_present(),
        "dxgi_available": True if dxgi_active else None,
        "dxgi_active": dxgi_active,
        # Niente probe WinRT implicito: capabilities() puo' essere chiamata
        # a ogni poll e RoInitialize ha effetti collaterali sull'apartment.
        "wgc_available": (_detect_wgc_type() if probe_wgc else _wgc_type_present)
        if IS_WINDOWS else False,
        "wgc_active": False,
        "crop_region": True,
        "cursor": IS_WINDOWS,
        "jpeg_in_memory": True,
        "screenshot_to_disk": False,
        "network": False,
        "worker_isolation": True,
        "fallback_engine": ENGINE_GDI if IS_WINDOWS else None,
        "metrics": FrameMetrics().snapshot(),
        "engine_label": engine_label(
            state.last_engine if state else None, False),
        "dxgi_circuit_open": False,
        "dxgi_cache_max_age_s": MAX_DXGI_CACHE_AGE_S,
        "last_error": state.last_error if state else None,
        "note": (
            "DXGI Desktop Duplication con fallback GDI CaptureBlt; "
            "WGC rilevata ma non attiva"
            if IS_WINDOWS else
            "cattura Windows non disponibile su questa piattaforma"),
    }


# ---------------------------------------------------------------------------
# CaptureService: worker persistente con timeout, restart e fallback
# ---------------------------------------------------------------------------

class CaptureService:
    """API principale per l'agente. Thread-safe: una richiesta alla volta.

    Sequenza per richiesta: worker persistente -> se timeout/crash,
    restart del worker e ritento forzando GDI (se engine=auto/DXGI con
    fallback) -> se anche quello fallisce, processo one-shot ->
    CaptureError con tutti i dettagli. ``timeout_s`` e' la deadline
    TOTALE della richiesta: i tentativi si dividono il budget residuo
    (il primo lascia una riserva per il ritento), non lo moltiplicano.
    Ogni richiesta porta un ``request_id`` (e numero di tentativo) che
    il worker riecheggia: una risposta con id diverso e' desync e il
    worker viene ucciso, mai servita come frame corrente.
    """

    def __init__(
        self,
        timeout_s: float = DEFAULT_SERVICE_TIMEOUT_S,
        worker_command: Optional[Sequence[str]] = None,
        allow_oneshot_fallback: bool = True,
        dxgi_crash_limit: int = 3,
        dxgi_circuit_cooldown_s: float = 60.0,
    ):
        self.timeout_s = float(timeout_s)
        # Circuit breaker DXGI: dopo N crash/hang consecutivi del worker
        # in un tentativo che poteva usare DXGI (mai per errori logici,
        # mai per il ritento GDI), GDI stabile dichiarato. Dopo il
        # cooldown una richiesta di prova (half-open) ritenta DXGI una
        # volta: successo DXGI richiude, nuovo crash riapre e fa
        # ripartire il cooldown. cooldown<=0 = solo reset manuale.
        self.dxgi_crash_limit = max(1, int(dxgi_crash_limit))
        self.dxgi_circuit_cooldown_s = float(dxgi_circuit_cooldown_s)
        self.dxgi_consecutive_crashes = 0
        self.dxgi_circuit_open = False
        self.dxgi_circuit_half_open = False
        self._dxgi_circuit_opened_at: Optional[float] = None
        self.dxgi_disabled_reason: Optional[str] = None
        self.last_worker_exit_code: Optional[int] = None
        self._worker_command = list(worker_command) if worker_command else None
        self.allow_oneshot_fallback = allow_oneshot_fallback
        self._lock = threading.Lock()
        self._worker: Optional[subprocess.Popen] = None
        self._stderr_lines: list[str] = []
        self._request_seq = 0
        self.restarts = 0
        self.requests = 0
        self.failures = 0
        self.last_engine: Optional[str] = None
        self.last_error: Optional[str] = None
        self.dxgi_active = False
        self.metrics = FrameMetrics()

    # -- circuit breaker ------------------------------------------------------
    def _circuit_retry_after_s(
            self, now: Optional[float] = None) -> Optional[float]:
        if not self.dxgi_circuit_open \
                or self.dxgi_circuit_cooldown_s <= 0 \
                or self._dxgi_circuit_opened_at is None:
            return None
        moment = time.monotonic() if now is None else now
        return max(0.0, self.dxgi_circuit_cooldown_s
                   - (moment - self._dxgi_circuit_opened_at))

    def _circuit_probe_due(self, now: Optional[float] = None) -> bool:
        retry_after = self._circuit_retry_after_s(now)
        return retry_after is not None and retry_after <= 0.0

    # -- ciclo di vita worker -------------------------------------------------
    def _command(self, mode: str) -> list[str]:
        if self._worker_command is not None:
            return list(self._worker_command)
        if not sys.executable:
            raise CaptureUnavailable("sys.executable non disponibile per il worker")
        return [sys.executable, str(Path(__file__).resolve()), mode]

    def _start_worker(self) -> subprocess.Popen:
        try:
            worker = subprocess.Popen(
                self._command("--worker"),
                stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace",
                bufsize=1, env=_child_env(),
            )
        except OSError as exc:
            raise CaptureError(f"worker cattura non avviabile: {exc}",
                               "worker_crashed") from exc
        self._worker = worker
        # Drain stderr per-istanza: la lista e' locale a questo worker,
        # il thread di un worker precedente non puo' scrivere nelle
        # righe del successore (ne' azzerarle).
        lines: list[str] = []
        worker._capture_stderr_lines = lines  # type: ignore[attr-defined]
        self._stderr_lines = lines

        def drain(stderr_lines: list[str] = lines,
                  stream: Any = worker.stderr) -> None:
            try:
                for line in stream:
                    stderr_lines.append(line.rstrip()[:500])
                    del stderr_lines[:-20]
            except Exception:
                pass

        threading.Thread(target=drain, daemon=True,
                         name="capture-worker-stderr").start()
        return worker

    @staticmethod
    def _worker_stderr(worker: subprocess.Popen) -> list[str]:
        return getattr(worker, "_capture_stderr_lines", []) or []

    def _kill_worker(self, wait_s: float = 2.0) -> None:
        worker, self._worker = self._worker, None
        if worker is None:
            return
        try:
            worker.kill()
        except Exception:
            pass
        try:
            worker.wait(timeout=max(0.0, wait_s))
        except Exception:
            pass
        for pipe in (worker.stdin, worker.stdout, worker.stderr):
            try:
                if pipe is not None:
                    pipe.close()
            except Exception:
                pass

    def close(self) -> None:
        with self._lock:
            worker = self._worker
            if worker is not None and worker.poll() is None:
                try:
                    assert worker.stdin is not None
                    worker.stdin.write(json.dumps({"command": "quit"}) + "\n")
                    worker.stdin.flush()
                    worker.wait(timeout=2)
                except Exception:
                    pass
            self._kill_worker()

    def __enter__(self) -> "CaptureService":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    # -- trasporto ------------------------------------------------------------
    def _check_response_id(self, response: Any,
                           payload: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(response, dict) or "ok" not in response:
            raise CaptureError("risposta worker malformata", "worker_crashed")
        # Id assente = worker legacy/custom: tollerato. Id presente ma
        # diverso = risposta di un'altra richiesta: desync, mai servirla.
        if "request_id" in response \
                and response["request_id"] != payload.get("request_id"):
            raise CaptureError(
                "risposta worker desincronizzata: request_id "
                f"{response['request_id']!r} invece di "
                f"{payload.get('request_id')!r}", "worker_crashed")
        if "attempt" in response \
                and response["attempt"] != payload.get("attempt"):
            raise CaptureError(
                "risposta worker desincronizzata: attempt "
                f"{response['attempt']!r} invece di "
                f"{payload.get('attempt')!r}", "worker_crashed")
        return response

    def _ask_worker(self, payload: dict[str, Any],
                    timeout_s: float) -> dict[str, Any]:
        worker = self._worker
        if worker is None or worker.poll() is not None:
            if worker is not None:
                self._kill_worker(wait_s=0.2)
            worker = self._start_worker()
        assert worker.stdin is not None and worker.stdout is not None
        try:
            worker.stdin.write(json.dumps(payload) + "\n")
            worker.stdin.flush()
        except (BrokenPipeError, OSError) as exc:
            self.last_worker_exit_code = worker.poll()
            self._kill_worker(wait_s=0.2)
            self.restarts += 1
            raise CaptureError(f"worker non raggiungibile: {exc}",
                               "worker_crashed") from exc

        lines: list[str] = []
        done = threading.Event()

        def reader() -> None:
            try:
                line = worker.stdout.readline()  # type: ignore[union-attr]
                if line:
                    lines.append(line)
            except Exception:
                pass
            finally:
                done.set()

        threading.Thread(target=reader, daemon=True,
                         name="capture-worker-stdout").start()
        if not done.wait(max(0.01, timeout_s)):
            self._kill_worker(wait_s=0.2)
            self.restarts += 1
            raise CaptureTimeout(
                f"worker cattura senza risposta entro {timeout_s:.2f}s: "
                "ucciso e da riavviare")
        if not lines:
            detail = " | ".join(self._worker_stderr(worker)[-4:])
            exit_code = worker.poll()
            if exit_code is None:
                try:
                    exit_code = worker.wait(timeout=0.5)
                except Exception:
                    exit_code = worker.poll()
            self.last_worker_exit_code = exit_code
            self._kill_worker(wait_s=0.2)
            self.restarts += 1
            unsigned = (exit_code & 0xFFFFFFFF) if exit_code is not None \
                else None
            av = unsigned == 0xC0000005
            error = CaptureError(
                "worker cattura terminato"
                + (f" (exit code {exit_code}"
                   + (f" / 0x{unsigned:08X}" if unsigned is not None else "")
                   + (", access violation" if av else "") + ")"
                   if exit_code is not None else "")
                + (f": {detail}" if detail else ""),
                "worker_crashed")
            error.worker_exit_code = exit_code
            raise error
        try:
            response = json.loads(lines[0])
        except ValueError as exc:
            self._kill_worker(wait_s=0.2)
            self.restarts += 1
            raise CaptureError("risposta worker non valida (non JSON)",
                               "worker_crashed") from exc
        try:
            return self._check_response_id(response, payload)
        except CaptureError:
            self._kill_worker(wait_s=0.2)
            self.restarts += 1
            raise

    def _ask_oneshot(self, payload: dict[str, Any],
                     timeout_s: float) -> dict[str, Any]:
        try:
            completed = subprocess.run(
                self._command("--oneshot"),
                input=json.dumps(payload) + "\n",
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=max(0.01, timeout_s), check=False,
                env=_child_env(),
            )
        except subprocess.TimeoutExpired as exc:
            raise CaptureTimeout(
                f"one-shot senza risposta entro {timeout_s:.2f}s") from exc
        except OSError as exc:
            raise CaptureError(f"one-shot non avviabile: {exc}",
                               "worker_crashed") from exc
        lines = [line.strip() for line in completed.stdout.splitlines()
                 if line.strip().startswith("{")]
        if not lines:
            detail = (completed.stderr or completed.stdout).strip()[-500:]
            self.last_worker_exit_code = completed.returncode
            unsigned = completed.returncode & 0xFFFFFFFF
            error = CaptureError(
                f"one-shot senza risposta (rc={completed.returncode}"
                f" / 0x{unsigned:08X}"
                + (", access violation" if unsigned == 0xC0000005 else "")
                + ")" + (f": {detail}" if detail else ""),
                "worker_crashed")
            error.worker_exit_code = completed.returncode
            raise error
        try:
            response = json.loads(lines[-1])
        except ValueError as exc:
            raise CaptureError("risposta one-shot non valida (non JSON)",
                               "worker_crashed") from exc
        return self._check_response_id(response, payload)

    @staticmethod
    def _result_from_response(response: dict[str, Any]) -> CaptureResult:
        if not response.get("ok"):
            error = response.get("error") or {}
            exc = CaptureError(
                str(error.get("message") or "cattura non riuscita"),
                str(error.get("code") or "capture_failed"))
            if error.get("phase"):
                exc.phase = str(error["phase"])
            raise exc
        try:
            jpeg = base64.b64decode(response["image_base64"], validate=True)
        except Exception as exc:
            raise CaptureError("frame worker non decodificabile",
                               "worker_crashed") from exc
        if not jpeg.startswith(b"\xff\xd8"):
            raise CaptureError("frame worker non e' un JPEG", "worker_crashed")
        return CaptureResult(jpeg=jpeg, info=dict(response.get("info") or {}))

    # -- API pubblica -----------------------------------------------------------
    def capture(
        self,
        monitor: str = "1",
        region: Any = None,
        max_width: Optional[int] = DEFAULT_MAX_WIDTH,
        quality: int = DEFAULT_JPEG_QUALITY,
        include_cursor: bool = True,
        engine: str = ENGINE_AUTO,
        allow_fallback: bool = True,
        acquire_timeout_ms: int = DEFAULT_ACQUIRE_TIMEOUT_MS,
        timeout_s: Optional[float] = None,
        force_fresh: bool = False,
    ) -> CaptureResult:
        request = CaptureRequest(
            monitor=monitor, region=parse_region(region), max_width=max_width,
            quality=quality, include_cursor=include_cursor, engine=engine,
            allow_fallback=allow_fallback,
            acquire_timeout_ms=acquire_timeout_ms,
            force_fresh=force_fresh)
        return self.capture_request(request, timeout_s=timeout_s)

    def capture_request(
        self, request: CaptureRequest, timeout_s: Optional[float] = None
    ) -> CaptureResult:
        timeout = float(timeout_s) if timeout_s else self.timeout_s
        if timeout <= 0:
            raise CaptureError("timeout_s deve essere positivo", "bad_request")
        started = time.monotonic()
        deadline = started + timeout
        errors: list[str] = []
        forced_gdi = False
        half_open_probe = False
        attempts = 0

        def budget(reserve_cap: float, reserve_fraction: float,
                   reserve_floor: float) -> float:
            """Budget del tentativo dentro la deadline totale, lasciando
            una riserva ai tentativi successivi."""
            remaining = deadline - time.monotonic()
            if remaining <= 0.02:
                return 0.0
            reserve = min(reserve_cap,
                          max(reserve_floor, remaining * reserve_fraction))
            return max(0.02, remaining - reserve) \
                if remaining > reserve else remaining

        with self._lock:
            self.requests += 1
            self._request_seq += 1
            request_id = f"cap-{self._request_seq}"
            payload = dict(request.as_dict(), request_id=request_id)
            if self.dxgi_circuit_open and IS_WINDOWS and (
                    request.engine in (ENGINE_AUTO, ENGINE_DXGI)):
                if self._circuit_probe_due():
                    # Cooldown scaduto: una prova half-open con DXGI.
                    half_open_probe = True
                    self.dxgi_circuit_half_open = True
                elif request.engine == ENGINE_AUTO \
                        or request.allow_fallback:
                    payload = dict(payload, engine=ENGINE_GDI)
                    forced_gdi = True
                else:
                    self.failures += 1
                    retry_after = self._circuit_retry_after_s()
                    raise CaptureUnavailable(
                        "DXGI disattivata dal circuit breaker dopo crash "
                        f"ripetuti ({self.dxgi_disabled_reason}); usa "
                        "GDI/auto, reset_dxgi_circuit()"
                        + (f" o riprova tra {retry_after:.0f}s"
                           if retry_after else ""))
            if deadline - time.monotonic() <= 0.02:
                # Deadline già scaduta in coda sul lock: inviare
                # comunque farebbe uccidere un worker sano per un
                # timeout che non è suo.
                self.failures += 1
                raise CaptureTimeout(
                    "deadline capture scaduta in attesa del servizio: "
                    "richiesta non inviata al worker")
            try:
                attempts += 1
                result = self._result_from_response(self._ask_worker(
                    dict(payload, attempt=attempts),
                    budget(2.0, 0.45, 0.30)))
                if forced_gdi:
                    result.info["dxgi_circuit_open"] = True
                    result.info["engine_forced"] = ENGINE_GDI
                    result.info["dxgi_disabled_reason"] = \
                        self.dxgi_disabled_reason
                if half_open_probe:
                    result.info["dxgi_circuit_half_open"] = True
                return self._record_success(
                    result, "worker", started, request_id, attempts, timeout)
            except CaptureError as exc:
                errors.append(str(exc))
                self.last_error = str(exc)
                # Ritento solo per guasti di trasporto (timeout/crash), non
                # per errori logici (monitor/region sbagliati): ritentare
                # quelli sprecherebbe solo tempo dello stream.
                logical_failure = exc.code in {
                    "bad_monitor", "bad_region", "bad_request", "bad_frame"}
                if logical_failure:
                    if half_open_probe:
                        # La prova non e' avvenuta: resta dovuta.
                        self.dxgi_circuit_half_open = False
                    self.failures += 1
                    raise
                if not forced_gdi:
                    self._note_dxgi_worker_failure(
                        request, exc, str(payload.get("engine")))
            # Restart gia' avvenuto in _ask_worker: ritenta forzando GDI se
            # il motore era automatico, altrimenti riprova com'era. Il
            # ritento GDI non conta mai per il circuit breaker DXGI.
            retry_payload = dict(payload)
            if IS_WINDOWS and (request.engine == ENGINE_AUTO
                               or (request.engine == ENGINE_DXGI
                                   and request.allow_fallback)):
                retry_payload["engine"] = ENGINE_GDI
            retry_budget = budget(1.0, 0.30, 0.15) \
                if self.allow_oneshot_fallback else \
                max(0.0, deadline - time.monotonic())
            if retry_budget > 0.02:
                try:
                    attempts += 1
                    result = self._result_from_response(self._ask_worker(
                        dict(retry_payload, attempt=attempts), retry_budget))
                    result.info["capture_mode"] = "worker-restarted"
                    result.info["worker_errors"] = errors
                    result.info["dxgi_circuit_open"] = self.dxgi_circuit_open
                    if self.dxgi_circuit_open:
                        result.info["engine_forced"] = ENGINE_GDI
                        result.info["dxgi_disabled_reason"] = \
                            self.dxgi_disabled_reason
                    return self._record_success(
                        result, "worker-restarted", started, request_id,
                        attempts, timeout)
                except CaptureError as exc:
                    errors.append(str(exc))
                    self.last_error = str(exc)
            else:
                errors.append("deadline totale esaurita prima del ritento")
            if self.allow_oneshot_fallback:
                oneshot_budget = deadline - time.monotonic()
                if oneshot_budget > 0.02:
                    try:
                        attempts += 1
                        result = self._result_from_response(self._ask_oneshot(
                            dict(retry_payload, attempt=attempts),
                            oneshot_budget))
                        result.info["capture_mode"] = "fallback-oneshot"
                        result.info["worker_errors"] = errors
                        return self._record_success(
                            result, "fallback-oneshot", started, request_id,
                            attempts, timeout)
                    except Exception as exc:
                        errors.append(f"one-shot: {exc}")
                        self.last_error = errors[-1]
                else:
                    errors.append(
                        "deadline totale esaurita prima dell'one-shot")
            if half_open_probe:
                self.dxgi_circuit_half_open = False
            self.failures += 1
            raise CaptureError(
                "Frame non riuscito. " + " | ".join(errors))

    def _note_dxgi_worker_failure(self, request: CaptureRequest,
                                  exc: CaptureError,
                                  payload_engine: str) -> None:
        """Conta solo crash/hang del worker in un tentativo che poteva
        usare DXGI (payload auto/DXGI, mai il ritento GDI forzato, mai
        errori logici o di fallback dichiarato); al limite apre il
        circuit breaker e fa partire il cooldown."""
        if not IS_WINDOWS:
            return
        if request.engine not in (ENGINE_AUTO, ENGINE_DXGI):
            return
        if payload_engine not in (ENGINE_AUTO, ENGINE_DXGI):
            return
        if exc.code not in ("worker_crashed", "capture_timeout"):
            return
        self.dxgi_consecutive_crashes += 1
        if self.dxgi_consecutive_crashes >= self.dxgi_crash_limit:
            self.dxgi_circuit_open = True
            self.dxgi_circuit_half_open = False
            self._dxgi_circuit_opened_at = time.monotonic()
            self.dxgi_active = False
            cooldown = (f"prova DXGI tra "
                        f"{self.dxgi_circuit_cooldown_s:.0f}s o "
                        if self.dxgi_circuit_cooldown_s > 0 else "")
            self.dxgi_disabled_reason = (
                f"{self.dxgi_consecutive_crashes} crash/hang consecutivi "
                f"del worker DXGI (ultimo: {exc}); GDI stabile, {cooldown}"
                "reset_dxgi_circuit() per riprovare subito")
            self.last_error = self.dxgi_disabled_reason

    def reset_dxgi_circuit(self) -> None:
        """Richiude il circuit breaker: il prossimo auto riprova DXGI."""
        with self._lock:
            self.dxgi_circuit_open = False
            self.dxgi_circuit_half_open = False
            self._dxgi_circuit_opened_at = None
            self.dxgi_consecutive_crashes = 0
            self.dxgi_disabled_reason = None

    def _record_success(self, result: CaptureResult, mode: str,
                        started: Optional[float] = None,
                        request_id: Optional[str] = None,
                        attempts: int = 1,
                        timeout_s: Optional[float] = None) -> CaptureResult:
        result.info.setdefault("capture_mode", mode)
        if request_id is not None:
            result.info["request_id"] = request_id
        result.info["capture_attempts"] = attempts
        if timeout_s is not None:
            result.info["capture_deadline_s"] = timeout_s
        # Worker-restarted/oneshot dopo un guasto = fallback dichiarato
        # anche se il motore finale è GDI "pulito".
        if mode in ("worker-restarted", "fallback-oneshot") or \
                result.info.get("worker_errors"):
            result.info["fallback_used"] = True
            if not result.info.get("fallback_reason"):
                errors = result.info.get("worker_errors") or []
                result.info["fallback_reason"] = (
                    " | ".join(str(item) for item in errors)[:500]
                    or f"recupero {mode}")
        result.info.setdefault("fallback_used", False)
        result.info.setdefault("fallback_reason", None)
        result.info.setdefault("monitor_fallback", None)
        self.last_engine = result.info.get("capture_engine")
        result.info["engine_label"] = engine_label(
            self.last_engine, bool(result.info["fallback_used"]))
        result.info["fallback_label"] = (
            result.info["engine_label"]
            if result.info["fallback_used"] else None)
        if self.last_engine == ENGINE_DXGI:
            # DXGI provata funzionante: breaker richiuso, contatore azzerato.
            self.dxgi_active = True
            self.dxgi_consecutive_crashes = 0
            self.dxgi_circuit_open = False
            self.dxgi_circuit_half_open = False
            self._dxgi_circuit_opened_at = None
            self.dxgi_disabled_reason = None
            result.info["dxgi_circuit_open"] = False
        elif self.dxgi_circuit_half_open:
            # Prova half-open riuscita solo via fallback GDI: DXGI non
            # e' provata, il breaker resta aperto e il cooldown riparte.
            self.dxgi_circuit_half_open = False
            self._dxgi_circuit_opened_at = time.monotonic()
            result.info["dxgi_circuit_open"] = True
            result.info["dxgi_disabled_reason"] = self.dxgi_disabled_reason
        else:
            result.info.setdefault("dxgi_circuit_open",
                                   self.dxgi_circuit_open)
        result.info["dxgi_circuit_retry_after_s"] = \
            self._circuit_retry_after_s()
        latency_ms = ((time.monotonic() - started) * 1000
                      if started is not None
                      else float(result.info.get("elapsed_ms") or 0.0))
        result.info["latency_ms"] = round(latency_ms, 2)
        result.info["metrics"] = self.metrics.record(
            latency_ms, len(result.jpeg), self.last_engine,
            bool(result.info["fallback_used"]),
            result.info.get("fallback_reason"),
            frame_cached=result.info.get("frame_cached"),
            content_age_ms=result.info.get("content_age_ms",
                                           result.info.get("frame_age_ms")),
            static_verified=bool(
                result.info.get("static_verified")))
        result.info["fps"] = result.info["metrics"]["fps"]
        return result

    def capabilities(self) -> dict[str, Any]:
        caps = capture_capabilities()
        metrics = self.metrics.snapshot()
        caps.update({
            "dxgi_active": self.dxgi_active,
            "dxgi_available": True if self.dxgi_active else caps["dxgi_available"],
            "engine": self.last_engine or caps["engine"],
            "worker_pid": self._worker.pid if self._worker else None,
            "worker_restarts": self.restarts,
            "requests": self.requests,
            "failures": self.failures,
            "last_error": self.last_error,
            "dxgi_circuit_open": self.dxgi_circuit_open,
            "dxgi_circuit_half_open": self.dxgi_circuit_half_open,
            "dxgi_circuit_cooldown_s": self.dxgi_circuit_cooldown_s,
            "dxgi_circuit_retry_after_s": self._circuit_retry_after_s(),
            "dxgi_consecutive_crashes": self.dxgi_consecutive_crashes,
            "dxgi_crash_limit": self.dxgi_crash_limit,
            "dxgi_disabled_reason": self.dxgi_disabled_reason,
            "last_worker_exit_code": self.last_worker_exit_code,
            "fallback_engine": ENGINE_GDI if IS_WINDOWS else None,
            "metrics": metrics,
            "engine_label": engine_label(
                self.last_engine, metrics["fallback_used"]),
        })
        if self.dxgi_circuit_open:
            caps["engine"] = ENGINE_GDI
            caps["dxgi_active"] = False
            caps["dxgi_available"] = False
            caps["note"] = ("circuit breaker DXGI aperto: GDI stabile "
                            "dichiarato, DXGI non ritentata fino a "
                            "cooldown/reset")
        return caps

    def status(self) -> dict[str, Any]:
        metrics = self.metrics.snapshot()
        return {
            "worker_pid": self._worker.pid if self._worker else None,
            "worker_alive": bool(self._worker and self._worker.poll() is None),
            "restarts": self.restarts,
            "requests": self.requests,
            "failures": self.failures,
            "last_engine": self.last_engine,
            "last_error": self.last_error,
            "dxgi_active": self.dxgi_active and not self.dxgi_circuit_open,
            "dxgi_circuit_open": self.dxgi_circuit_open,
            "dxgi_circuit_half_open": self.dxgi_circuit_half_open,
            "dxgi_circuit_cooldown_s": self.dxgi_circuit_cooldown_s,
            "dxgi_circuit_retry_after_s": self._circuit_retry_after_s(),
            "dxgi_consecutive_crashes": self.dxgi_consecutive_crashes,
            "dxgi_crash_limit": self.dxgi_crash_limit,
            "dxgi_disabled_reason": self.dxgi_disabled_reason,
            "last_worker_exit_code": self.last_worker_exit_code,
            "wgc_active": False,
            "metrics": metrics,
            "engine_label": engine_label(
                self.last_engine, metrics["fallback_used"]),
        }


# ---------------------------------------------------------------------------
# CLI worker / one-shot / diagnostica (nessun file, nessuna rete)
# ---------------------------------------------------------------------------

def _worker_loop() -> int:
    state = WorkerState()
    try:
        for line in sys.stdin:
            line = line.strip()
            if not line:
                continue
            try:
                payload = json.loads(line)
            except ValueError:
                payload = None
            if isinstance(payload, dict) and payload.get("command") == "quit":
                break
            response = handle_request(payload, state)
            sys.stdout.write(json.dumps(response) + "\n")
            sys.stdout.flush()
    finally:
        state.close()
    return 0


def _oneshot() -> int:
    line = sys.stdin.readline()
    try:
        payload = json.loads(line) if line.strip() else {}
    except ValueError:
        payload = None
    state = WorkerState()
    try:
        print(json.dumps(handle_request(payload, state)))
    finally:
        state.close()
    return 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args == ["--worker"]:
        return _worker_loop()
    if args == ["--oneshot"]:
        return _oneshot()
    if args == ["--capabilities"]:
        print(json.dumps(capture_capabilities(probe_wgc=True), indent=2))
        return 0
    if args == ["--monitors"]:
        print(json.dumps([m.as_dict() for m in list_monitors()], indent=2))
        return 0
    print("uso: muse_capture.py --worker|--oneshot|--capabilities|--monitors",
          file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
