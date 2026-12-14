# Prestazioni percorso frame/JPEG/stream (v77 parte B)

Misure in **simulazione Linux** con `tools/bench_capture.py`: frame
sintetico deterministico 1920×1080 BGRA (8.294.400 byte, gradienti +
blocchi + rumore a tile, JPEG q72 a 1600×900 = 333.440 byte, più
rumoroso di un desktop reale), encoder Pillow, Python 3.12.3, VM
condivisa. Su Windows l'encoder è GDI+ e la cattura DXGI/GDI: quei
tempi **non** sono misurati qui e vanno verificati sul PC reale; copie,
pipeline, cache e trasporto sono gli stessi.

Riproduzione: `python3 tools/bench_capture.py` (`--json`, `--quick`).
La corsa "dopo" è avvenuta con altri lavori in parallelo sulla stessa
VM (load ~1,5–2 su 1,5 CPU): per i casi lunghi la mediana è inquinata,
si riporta il **minimo** su 15 ripetizioni (stabile tra tre corse);
per i casi corti mediana e minimo coincidono quasi.

## Colli misurati (prima)

1. **Encode JPEG + downscale Pillow**: ~84 ms min a 1920→1600 q72.
   È il collo dominante del percorso Pillow (Linux/fallback). Dentro:
   resize LANCZOS su 4 canali RGBA + `convert("RGB")`.
2. **Cursore prima del crop**: copia dell'intero frame (`bytearray` +
   `bytes`, 2×8,3 MB) anche con crop 800×600 o cursore fuori vista;
   composite per-pixel 0,64 ms per uno sprite 32×32 opaco.
3. **Desktop statico**: a ogni frame la cache JPEG veniva ri-codificata
   in base64 per la pipe worker (0,48 ms) e la cache a una sola voce
   si buttava fuori da sola alternando stream/crop/screenshot.
4. **Trasporto worker**: base64-in-JSON andata+ritorno ~2,8 ms min per
   un JPEG da 333 KB (encode 0,45 + dumps 1,17 + loads 0,49 + decode
   0,81 ms misurati separatamente).
5. **Copie righe**: unpack con pitch, crop e stitch creavano `bytes`
   temporanei per riga; stitch allocava il canvas e poi scriveva
   l'alpha con assegnazione a stride.
6. **Media**: `inspect_image` (sha256 dell'intero input) chiamato due
   volte per azione; `convert("RGB")` ridondante su immagini già RGB.
7. Non colli: `FrameMetrics.record` 0,019 ms; thread reader per
   richiesta worker ~0,06 ms (spawn+join misurati) contro intervallo
   stream 40 ms; unpack senza pitch e crop a frame intero erano già
   zero-copy per ottimizzazione CPython (verificato per identità).

## Prima / dopo (ms, minimo; mediana dove diversa in modo utile)

| caso | prima | dopo | nota |
|---|---:|---:|---|
| encode JPEG 1920→1600 q72 (Pillow) | 83,6 | 64,0 | BGRX, −23% |
| process senza cursore | 84,0 | 63,7 | segue encode |
| process con cursore | 85,5 | 65,0 | segue encode + composite |
| process cursore fuori crop 800×600 | 5,9 | 3,3 | niente copia frame intero |
| process cursore in crop 800×600 | 5,7 | 3,3 | crop prima, in place |
| process crop senza cursore | 4,1 | 3,3 | BGRX |
| composite sprite 32×32 opaco | 0,62 | 0,019 | righe opache in blocco |
| handle statico, cache hit | 0,46 | 0,021 | base64 riusata dalla cache |
| unpack pitch +256 | 1,77 | 1,61 | righe memoryview |
| crop 800×600 | 0,57 | 0,49 | righe memoryview |
| stitch 2×1920×1080 | 7,4 | 6,7–7,8 | banda memoria, nessun claim |
| swap R/B (formato RGBA DXGI) | 5,6 | 5,6 | invariato, vedi sotto |
| trasporto base64+JSON roundtrip | 2,8 | 2,8 | protocollo invariato |
| media Pillow crop+resize q88 | 39,2 | 39,0 | invariato (one-shot) |
| FrameMetrics record | 0,011 | 0,011 | non un collo |

JPEG byte-identico prima/dopo a parità di input con alpha 255
(verificato). Con alpha ≠ 255 il nuovo encoder Pillow **ignora**
l'alpha come GDI+ (`Format32bppRgb`): prima il resize RGBA
alpha-pesato alterava i colori (es. alpha 0 da DIB GDI).

## Ottimizzazioni adottate

- `muse_capture._encode_jpeg_pillow`: `Image.frombytes("RGB", …,
  "raw", "BGRX")`, niente quarto canale né `convert`.
- `process_raw_frame`: crop prima del cursore; il cursore si compone
  in place nel crop; frame intero copiato solo se il cursore va nella
  vista intera; fuori vista nessuna copia. Flag `cursor_drawn`
  preservato con semantica storica (riferito all'intero frame, anche
  pixel opachi solo fuori vista).
- `composite_cursor`: clipping una volta sola, righe sprite
  interamente opache/trasparenti in blocco, resto per-pixel identico
  (equivalenza contro riferimento naive su sprite casuali nei test).
- `unpack_mapped_rows`/`crop_bgra`/`stitch_bgra`: righe via
  `memoryview` (niente temporanei per riga), zero-copy esplicito per
  `bytes` già esatti, canvas stitch da pattern nero opaco.
- DXGI `_copy_to_cpu`: vista `ctypes` sulla texture mappata invece di
  `string_at` intermedio; una sola copia owned (con pitch si risparmia
  una copia dell'intero frame). La vista muore prima dell'Unmap.
- GDI+ `_encode_jpeg_gdiplus`: `scan0` vista zero-copy se il buffer è
  scrivibile (`bytearray` da crop/cursore); `bytes` immutabili restano
  copiati come prima.
- Cache JPEG processati: LRU limitata a 4 voci (stream/crop/
  screenshot/secondo monitor non si sfrattano a vicenda) con stringa
  base64 riusata; evizione in coppia, memoria limitata.
- `muse_media`: inspect sorgente una volta sola per azione (niente
  secondo sha256), niente `convert("RGB")` su immagini già RGB,
  probe backend una volta per chiamata in `media_capabilities`.
- `agent` stream MJPEG: header multipart in una sola `write`
  (`wfile` non bufferizzato: una write = una send), JPEG senza copie;
  crop fallback senza `convert` ridondante.

## Misurato e NON adottato (con motivo)

- **Helper nativo (.pyd/DLL)**: non fattibile senza rompere
  l'installazione. `START.bat` usa qualsiasi Python ≥3.10 da PATH,
  niente pip/build: servirebbe una matrice di binari per
  versione/architettura, non firmati (antivirus/SmartScreen), con
  fallback Python da mantenere comunque. I punti caldi sono già
  nativi (DXGI/GDI/GDI+/Pillow, memcpy delle slice); restano loop
  Python su sprite e righe, ora marginali.
- **Trasporto binario worker** (niente base64): risparmierebbe ~2,8 ms
  su JPEG da 333 KB, ma cambia il protocollo pipe (framing, timeout,
  desync, one-shot, worker custom nei test). Rischio logico alto per
  un guadagno piccolo rispetto a encode/cattura: non in questa parte.
- **Resize BILINEAR/BOX** invece di LANCZOS: 36/29 ms contro 79
  misurati, ma cambia la qualità visiva (testo più morbido): è una
  decisione di prodotto, non un'ottimizzazione trasparente.
- **`Image.thumbnail`** al posto di `resize`: nessun guadagno stabile
  interleaved e dimensioni diverse da `scaled_dimensions` per aspect
  dispari (131 mismatch in sweep): scartato.
- **Media `optimize=True`** nel save Pillow: costa ~7,3 contro 2,4 ms
  ma riduce il file ~5%; media è one-shot/export, resta.
- **Cache sprite cursore per handle**: l'estrazione avviene a ogni
  frame DXGI, ma un handle riusato da un cursore diverso darebbe lo
  sprite sbagliato; non verificabile da Linux: non adottata.
- **Single-flight multi-tab** in `capture_frame` (riuso frame <20 ms):
  cambierebbe freschezza/`frame_version` per screenshot e audit;
  confligge con la semantica condivisa v76 da decidere a parte.
- **Reader persistente** per la pipe worker: risparmia ~0,06 ms/frame
  e aggiunge rischio desync tra worker riavviati: non vale.
- **`_swap_rb` via memoryview**: misurato 41 ms contro 5,7 (slice a
  stride su memoryview è lenta): resta l'implementazione a slice
  `bytes`. Riguarda solo il formato DXGI RGBA, non il comune BGRA.
- **Skip dei frame MJPEG identici**: cambierebbe cadenza/fps dichiarati
  e timeout client; la cache lato worker rende già economico il
  desktop statico.

## Limiti

- Numeri Linux/Pillow: il percorso Windows (DXGI, GDI, GDI+, pipe
  reali, browser) va misurato sul PC reale prima di dichiarare fps.
- Il frame sintetico è più rumoroso di un desktop reale: JPEG e tempi
  encode sono un limite superiore, i rapporti restano indicativi.
