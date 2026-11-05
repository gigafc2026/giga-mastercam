"""Konstanta dan path yang dipakai bersama oleh master desktop."""

from __future__ import annotations

from pathlib import Path

APP_NAME = "Giga MasterCam"
VERSION = "1.0.0"

BASE_DIR = Path(__file__).resolve().parent.parent
SLAVE_DIR = BASE_DIR / "slave"
DATA_DIR = BASE_DIR / "data"
CERT_DIR = DATA_DIR / "certs"

# Batas keras: maksimal 8 HP bisa streaming bersamaan.
MAX_CAMERAS = 8

# Port default. WebSocket ikut di port yang sama dengan halaman (lihat
# master/wsserver.py untuk alasannya: satu origin TLS = tidak perlu
# memercayai sertifikat self-signed dua kali di HP).
DEFAULT_HTTP_PORT = 8443        # HTTPS: halaman HP + REST API + WSS
DEFAULT_PLAIN_HTTP_PORT = 8080  # HTTP biasa (mode --no-tls)
REDIRECT_PORT = 8080            # hanya redirect ke HTTPS (mode TLS)

# Ukuran keluaran virtual camera (format yang diminta aplikasi PC).
DEFAULT_OUT_WIDTH = 1280
DEFAULT_OUT_HEIGHT = 720
DEFAULT_OUT_FPS = 30

# Zoom digital (crop tengah) untuk gambar yang dikirim ke virtual camera.
MIN_ZOOM = 1.0
MAX_ZOOM = 5.0
ZOOM_STEP = 0.25

# Batas frame yang diterima dari satu HP.
MAX_FRAME_BYTES = 8 * 1024 * 1024
MAX_FRAME_RATE = 60

# Statistik.
STATS_WINDOW = 2.0      # detik, jendela hitung fps/bitrate
STALL_AFTER = 3.0       # detik tanpa frame -> dianggap macet
TOKEN_TTL = 12 * 3600   # detik, umur token pairing
MAX_TOKENS = 128

# Resolusi yang ditawarkan ke HP (dipakai slave lewat /api/info).
CAPTURE_PRESETS = [
    {"label": "480p (hemat kuota Wi-Fi)", "width": 854, "height": 480},
    {"label": "720p (rekomendasi)", "width": 1280, "height": 720},
    {"label": "1080p (Wi-Fi kuat)", "width": 1920, "height": 1080},
]
DEFAULT_CAPTURE_WIDTH = 1280
DEFAULT_CAPTURE_HEIGHT = 720
DEFAULT_CAPTURE_FPS = 24
DEFAULT_JPEG_QUALITY = 0.62
