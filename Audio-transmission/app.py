"""
audio_stream_server.py
──────────────────────
Device A  ──HDMI──►  Capture card (MS2109 / USB Digital Audio)
                           │ USB
                           ▼
                       Device B (NUC)  ◄── runs this script
                           │
                      http://NUC_IP:7123
                           │
                    Browser on any device
                    (headphones plugged into NUC, etc.)

Key features
  • Auto-detects the USB capture card by name keywords
  • Mono capture → upmixed to stereo so browsers play through both ears
  • VU-meter diagnostic page  →  http://NUC_IP:7123/diag
  • /health JSON endpoint for quick sanity checks
  • Broadcaster hub: one capture thread → N simultaneous clients
  • Async-safe: blocking reads run in a thread-pool executor
"""

import os
import struct
import asyncio
import threading
import queue
import time
import pyaudio
from fastapi import FastAPI
from starlette.responses import StreamingResponse, HTMLResponse, FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
import uvicorn
from fastapi.middleware.cors import CORSMiddleware

# ── App setup ──────────────────────────────────────────────────────────────
app = FastAPI()
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

script_dir = os.path.dirname(os.path.realpath(__file__))
static_dir = os.path.join(script_dir, "static")
if os.path.isdir(static_dir):
    app.mount("/static", StaticFiles(directory=static_dir), name="static")

@app.get("/favicon.ico", include_in_schema=False)
async def favicon():
    p = os.path.join(static_dir, "favicon.ico")
    return FileResponse(p) if os.path.exists(p) else HTMLResponse("", status_code=204)

# ── Audio constants ─────────────────────────────────────────────────────────
FORMAT        = pyaudio.paInt16
CAPTURE_RATE  = 48000          # sample rate of capture card
OUT_CHANNELS  = 2              # always stream stereo to the browser
CHUNK         = 4096           # frames per read (~85 ms at 48 kHz)

# Keywords matched against device name (lower-case) to find the capture card
DEVICE_KEYWORDS = [
    "ms2109",
    "digital audio interface",
    "usb digital audio",
    "usb audio",
    "capture",
    "hdmi",
]

# ── Device detection ────────────────────────────────────────────────────────
def find_capture_device(pa: pyaudio.PyAudio):
    """
    Print every input device, then return (index, hw_channel_count)
    for the first device whose name matches a keyword.
    """
    print("\n─── Available INPUT devices ────────────────────────────────")
    found_idx = None
    found_ch  = 1
    for i in range(pa.get_device_count()):
        info = pa.get_device_info_by_index(i)
        ch   = int(info.get("maxInputChannels", 0))
        if ch < 1:
            continue
        name = info.get("name", "")
        rate = int(info.get("defaultSampleRate", 0))
        print(f"  [{i:2d}]  {name:<45s}  ch={ch}  rate={rate}")
        if found_idx is None:
            for kw in DEVICE_KEYWORDS:
                if kw in name.lower():
                    found_idx = i
                    found_ch  = ch
                    print(f"         ↑ MATCHED keyword '{kw}'")
                    break
    print("────────────────────────────────────────────────────────────\n")
    return found_idx, found_ch


pa_instance = pyaudio.PyAudio()
MIC_INDEX, CAPTURE_CHANNELS = find_capture_device(pa_instance)

print(f"Capture device : index={MIC_INDEX}  hw_channels={CAPTURE_CHANNELS}")
if MIC_INDEX is None:
    raise RuntimeError(
        "No capture-card audio device found.\n"
        "  → Check the printed list above and add a matching keyword to DEVICE_KEYWORDS,\n"
        "  → or hardcode:  MIC_INDEX = <number>  CAPTURE_CHANNELS = <1 or 2>"
    )

# ── Mono → stereo upmix ─────────────────────────────────────────────────────
def upmix_mono_to_stereo(mono_bytes: bytes) -> bytes:
    """
    Duplicate each 16-bit sample into L+R channels.
    Called only when the capture card reports 1 channel.
    """
    count   = len(mono_bytes) // 2
    samples = struct.unpack(f"<{count}h", mono_bytes)
    stereo  = []
    for s in samples:
        stereo.append(s)   # Left
        stereo.append(s)   # Right (identical — centre-panned)
    return struct.pack(f"<{len(stereo)}h", *stereo)

# ── WAV header (streaming / unknown length) ─────────────────────────────────
def make_wav_header(rate: int, channels: int) -> bytes:
    block_align = channels * 2          # 16-bit PCM
    byte_rate   = rate * block_align
    h  = b"RIFF" + (0xFFFFFFFF).to_bytes(4, "little") + b"WAVE"
    h += b"fmt " + (16).to_bytes(4, "little")
    h += (1).to_bytes(2, "little")                       # PCM format tag
    h += channels.to_bytes(2,   "little")
    h += rate.to_bytes(4,       "little")
    h += byte_rate.to_bytes(4,  "little")
    h += block_align.to_bytes(2,"little")
    h += (16).to_bytes(2,       "little")                # bits per sample
    h += b"data" + (0xFFFFFFFF).to_bytes(4, "little")
    return h

WAV_HEADER = make_wav_header(CAPTURE_RATE, OUT_CHANNELS)

# ── Level meter shared state (used by /level endpoint → /diag page) ─────────
_level_lock = threading.Lock()
_peak_level = 0   # 0-100

def _compute_level(raw: bytes) -> int:
    if not raw:
        return 0
    count   = len(raw) // 2
    samples = struct.unpack(f"<{count}h", raw)
    peak    = max(abs(s) for s in samples) if samples else 0
    return min(100, int(peak * 100 / 32767))

# ── Broadcaster hub ──────────────────────────────────────────────────────────
class AudioBroadcaster:
    """
    One background capture thread reads from PyAudio and fans audio chunks
    out to all connected HTTP streaming clients via per-client queues.
    """

    def __init__(self):
        self._lock    = threading.Lock()
        self._clients : list[queue.Queue] = []
        self._thread  : threading.Thread | None = None
        self._running = False
        self._stream  = None

    def _loop(self):
        global _peak_level
        print("[Broadcaster] Capture thread starting …")
        try:
            self._stream = pa_instance.open(
                format             = FORMAT,
                channels           = CAPTURE_CHANNELS,
                rate               = CAPTURE_RATE,
                input              = True,
                input_device_index = MIC_INDEX,
                frames_per_buffer  = CHUNK,
            )
            print(
                f"[Broadcaster] Stream open — "
                f"device={MIC_INDEX}  hw_ch={CAPTURE_CHANNELS}  "
                f"rate={CAPTURE_RATE}  chunk={CHUNK}  "
                f"upmix={'yes' if CAPTURE_CHANNELS==1 else 'no'}"
            )

            while self._running:
                try:
                    raw = self._stream.read(CHUNK, exception_on_overflow=False)
                except OSError as e:
                    print(f"[Broadcaster] Read error: {e} — retrying in 1 s")
                    time.sleep(1)
                    continue

                # Update VU meter
                with _level_lock:
                    _peak_level = _compute_level(raw)

                # Upmix mono → stereo when the capture card is 1-channel
                chunk = upmix_mono_to_stereo(raw) if CAPTURE_CHANNELS == 1 else raw

                # Send to every client queue; drop clients whose queue is full
                with self._lock:
                    stale = []
                    for q in self._clients:
                        try:
                            q.put_nowait(chunk)
                        except queue.Full:
                            stale.append(q)
                    for q in stale:
                        self._clients.remove(q)
                        print("[Broadcaster] Dropped slow/disconnected client.")

        except Exception as exc:
            print(f"[Broadcaster] Fatal error: {exc}")
        finally:
            if self._stream:
                self._stream.stop_stream()
                self._stream.close()
                self._stream = None
            print("[Broadcaster] Capture thread stopped.")

    def _ensure_running(self):
        if self._thread and self._thread.is_alive():
            return
        self._running = True
        self._thread  = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def subscribe(self) -> queue.Queue:
        q: queue.Queue = queue.Queue(maxsize=120)
        with self._lock:
            self._clients.append(q)
            self._ensure_running()
        print(f"[Broadcaster] +client  total={len(self._clients)}")
        return q

    def unsubscribe(self, q: queue.Queue):
        with self._lock:
            try:
                self._clients.remove(q)
            except ValueError:
                pass
        print(f"[Broadcaster] -client  total={len(self._clients)}")


broadcaster = AudioBroadcaster()

# ── Async streaming generator ────────────────────────────────────────────────
async def audio_generator():
    q    = broadcaster.subscribe()
    loop = asyncio.get_event_loop()
    try:
        yield WAV_HEADER
        while True:
            # queue.get() is blocking — run it in a thread-pool so the
            # FastAPI event loop is never blocked
            chunk = await loop.run_in_executor(None, q.get)
            yield chunk
    except asyncio.CancelledError:
        pass
    finally:
        broadcaster.unsubscribe(q)

# ── HTML: main player ────────────────────────────────────────────────────────
MAIN_PAGE = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Live HDMI Audio</title>
  <style>
    * { box-sizing: border-box; margin: 0; padding: 0; }
    body {
      font-family: 'Segoe UI', Arial, sans-serif;
      background: #0f0f0f; color: #e0e0e0;
      display: flex; flex-direction: column;
      align-items: center; justify-content: center;
      min-height: 100vh; gap: 24px; padding: 20px;
    }
    h1  { font-size: 1.6rem; letter-spacing: 1px; color: #fff; }
    .card {
      background: #1c1c1c; border-radius: 16px;
      padding: 32px; width: 100%; max-width: 520px;
      box-shadow: 0 8px 32px rgba(0,0,0,.5);
    }
    audio { width: 100%; margin-top: 8px; accent-color: #4fc3f7; }
    .info { font-size: .82rem; color: #888; margin-top: 14px; text-align: center; }
    .badge {
      display: inline-block; background: #263238;
      border-radius: 6px; padding: 2px 10px;
      font-size: .78rem; color: #4fc3f7; margin: 2px;
    }
    a { color: #4fc3f7; text-decoration: none; }
    a:hover { text-decoration: underline; }
  </style>
</head>
<body>
  <h1>&#127925; Live HDMI Audio Stream</h1>
  <div class="card">
    <audio id="player" controls autoplay>
      <source src="/audio" type="audio/wav">
      Your browser does not support audio streaming.
    </audio>
    <div class="info">
      <span class="badge">48 000 Hz</span>
      <span class="badge">Stereo</span>
      <span class="badge">PCM 16-bit</span>
      


      Audio not playing? Press &#9654; or open
      <a href="/diag" target="_blank">diagnostics</a>
      to verify the signal.
    </div>
  </div>
  <script>
    const p = document.getElementById('player');
    let retries = 0;
    function reconnect() {
      const delay = Math.min(500 * ++retries, 5000);
      console.warn('Stream issue — reconnecting in', delay, 'ms');
      setTimeout(() => { p.load(); p.play().catch(() => {}); }, delay);
    }
    p.addEventListener('error',   reconnect);
    p.addEventListener('ended',   reconnect);
    p.addEventListener('stalled', reconnect);
    // reset back-off after successful playback
    p.addEventListener('playing', () => { retries = 0; });
  </script>
</body>
</html>"""

# ── HTML: diagnostics / VU meter ─────────────────────────────────────────────
DIAG_PAGE = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <title>Audio Diagnostics</title>
  <style>
    body { font-family: monospace; background:#111; color:#ccc;
           max-width:600px; margin:40px auto; padding:20px; }
    h2   { color:#4fc3f7; margin-bottom:16px; }
    .row { display:flex; justify-content:space-between;
           border-bottom:1px solid #222; padding:6px 0; }
    .k   { color:#aaa; }
    .v   { color:#fff; font-weight:bold; }
    #bar-wrap { background:#222; border-radius:4px;
                height:26px; margin:20px 0 4px; overflow:hidden; }
    #bar { height:100%; width:0%; background:#4fc3f7;
           transition:width .1s linear; border-radius:4px; }
    #lvl { text-align:center; font-size:.85rem; color:#888; margin-bottom:20px; }
    a    { color:#4fc3f7; }
    .note { font-size:.78rem; color:#666; margin-top:8px; }
  </style>
</head>
<body>
  <h2>&#128295; Audio Diagnostics</h2>

  <div id="info">Loading device info…</div>

  <div id="bar-wrap"><div id="bar"></div></div>
  <div id="lvl">Peak level: waiting…</div>
  <p class="note">
    &#9679; Bar moves = audio signal detected on Device A

    &#9679; Bar silent = check HDMI cable, capture card, or YouTube volume
  </p>

  

  <p><a href="/">&#8592; Back to player</a></p>

  <script>
    async function loadInfo() {
      try {
        const r = await fetch('/health');
        const d = await r.json();
        document.getElementById('info').innerHTML =
          Object.entries(d).map(([k,v]) =>
            `<div class="row">
               <span class="k">${k}</span>
               <span class="v">${v}</span>
             </div>`
          ).join('');
      } catch(e) {
        document.getElementById('info').textContent = 'Could not load health data.';
      }
    }

    async function pollLevel() {
      try {
        const r   = await fetch('/level');
        const d   = await r.json();
        const pct = d.peak;
        const bar = document.getElementById('bar');
        bar.style.width      = pct + '%';
        bar.style.background = pct > 80 ? '#ef5350'
                             : pct > 30 ? '#ffca28'
                             :            '#4fc3f7';
        document.getElementById('lvl').textContent = `Peak level: ${pct}%`;
      } catch(e) {}
      setTimeout(pollLevel, 120);
    }

    loadInfo();
    pollLevel();
  </script>
</body>
</html>"""

# ── Routes ────────────────────────────────────────────────────────────────────
@app.get("/", response_class=HTMLResponse)
async def homepage():
    return MAIN_PAGE

@app.get("/diag", response_class=HTMLResponse)
async def diag_page():
    return DIAG_PAGE

@app.get("/audio")
async def audio_feed():
    return StreamingResponse(
        audio_generator(),
        media_type="audio/wav",
        headers={
            "Cache-Control"         : "no-cache, no-store, must-revalidate",
            "Pragma"                : "no-cache",
            "X-Content-Type-Options": "nosniff",
        },
    )

@app.get("/health")
async def health():
    return {
        "status"          : "ok",
        "device_index"    : MIC_INDEX,
        "hw_channels"     : CAPTURE_CHANNELS,
        "stream_channels" : OUT_CHANNELS,
        "sample_rate"     : CAPTURE_RATE,
        "chunk_frames"    : CHUNK,
        "upmix_active"    : CAPTURE_CHANNELS == 1,
    }

@app.get("/level")
async def level_endpoint():
    with _level_lock:
        return {"peak": _peak_level}

# ── Entry point ───────────────────────────────────────────────────────────────
if __name__ == "__main__":
    import socket
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        local_ip = s.getsockname()[0]
        s.close()
    except Exception:
        local_ip = "127.0.0.1"

    print(f"\n{'='*55}")
    print(f"  Player      →  http://{local_ip}:7123/")
    print(f"  Diagnostics →  http://{local_ip}:7123/diag")
    print(f"  Health JSON →  http://{local_ip}:7123/health")
    print(f"{'='*55}\n")

    uvicorn.run(app, host="0.0.0.0", port=7123)