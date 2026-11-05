"""Registry kamera yang aman dipakai dari banyak thread.

Server (thread asyncio + thread HTTP) menulis frame ke sini, UI Tk membaca
snapshot-nya, dan virtual camera mengambil frame aktif. Semua akses dilindungi
satu RLock.
"""

from __future__ import annotations

import secrets
import threading
import time
from collections import deque
from dataclasses import dataclass, field

from .config import (
    MAX_CAMERAS,
    MAX_TOKENS,
    STATS_WINDOW,
    STALL_AFTER,
    TOKEN_TTL,
)
from .frames import clamp_zoom


@dataclass
class Camera:
    slot: int
    name: str = ""
    device_id: str = ""
    remote: str = ""
    connected: bool = False
    width: int = 0
    height: int = 0
    frames: int = 0
    connected_at: float = 0.0
    last_frame_at: float = 0.0
    jpeg: bytes | None = None
    version: int = 0
    owner: str = ""
    _times: deque[float] = field(default_factory=deque, repr=False)
    _bytes: deque[tuple[float, int]] = field(default_factory=deque, repr=False)

    def _prune(self, now: float) -> None:
        cutoff = now - STATS_WINDOW
        while self._times and self._times[0] < cutoff:
            self._times.popleft()
        while self._bytes and self._bytes[0][0] < cutoff:
            self._bytes.popleft()

    def _span(self, now: float) -> float:
        if not self._times:
            return STATS_WINDOW
        first = self._times[0]
        return max(0.4, min(STATS_WINDOW, now - first))

    def fps(self, now: float) -> float:
        self._prune(now)
        return round(len(self._times) / self._span(now), 1)

    def bitrate_kbps(self, now: float) -> float:
        self._prune(now)
        total = sum(size for _, size in self._bytes)
        return round(total * 8 / 1000.0 / self._span(now), 1)

    def stalled(self, now: float) -> bool:
        return self.connected and (now - self.last_frame_at) > STALL_AFTER

    def to_dict(self, now: float) -> dict:
        return {
            "slot": self.slot,
            "name": self.name,
            "deviceId": self.device_id,
            "remote": self.remote,
            "connected": self.connected,
            "width": self.width,
            "height": self.height,
            "fps": self.fps(now),
            "bitrateKbps": self.bitrate_kbps(now),
            "frames": self.frames,
            "stalled": self.stalled(now),
            "hasVideo": self.jpeg is not None,
            "version": self.version,
            "uptime": round(now - self.connected_at, 1) if self.connected else 0.0,
        }


class Hub:
    """Kumpulan maksimal ``max_cameras`` kamera + token pairing."""

    def __init__(
        self,
        max_cameras: int = MAX_CAMERAS,
        pin: str | None = None,
        pin_required: bool = True,
    ) -> None:
        self.max_cameras = max(1, min(int(max_cameras), MAX_CAMERAS))
        self.pin_required = bool(pin_required)
        self._lock = threading.RLock()
        self._pin = str(pin) if pin else self._new_pin()
        self._tokens: dict[str, tuple[str, float]] = {}
        self._cameras: dict[int, Camera] = {}
        self._active_slot: int | None = None
        self._messages: deque[tuple[float, str]] = deque(maxlen=60)
        self._mirror = False
        self._zoom = 1.0
        self.log(f"{self.max_cameras} slot kamera siap")

    # ------------------------------------------------------------------ util
    @staticmethod
    def _new_pin() -> str:
        return f"{secrets.randbelow(900000) + 100000}"

    def now(self) -> float:
        return time.time()

    def log(self, text: str) -> None:
        with self._lock:
            self._messages.append((time.time(), text))

    def messages(self, limit: int = 8) -> list[dict]:
        with self._lock:
            items = list(self._messages)[-limit:]
        return [{"at": at, "text": text} for at, text in reversed(items)]

    # --------------------------------------------------------------- pairing
    @property
    def pin(self) -> str:
        with self._lock:
            return self._pin

    def new_pin(self) -> str:
        """Ganti PIN; token lama ikut dicabut."""
        with self._lock:
            self._pin = self._new_pin()
            self._tokens.clear()
        self.log("PIN baru dibuat, token lama dicabut")
        return self._pin

    def pair(
        self,
        pin: str,
        device_id: str = "",
        name: str = "",
        remote: str = "",
    ) -> str | None:
        """Tukar PIN dengan token. ``None`` berarti PIN salah."""
        with self._lock:
            if self.pin_required and not secrets.compare_digest(
                str(pin or "").strip(), self._pin
            ):
                self.log(f"PIN salah dari {remote or '?'}")
                return None
            self._prune_tokens()
            if len(self._tokens) >= MAX_TOKENS:
                oldest = min(self._tokens, key=lambda t: self._tokens[t][1])
                self._tokens.pop(oldest, None)
            token = secrets.token_urlsafe(24)
            self._tokens[token] = (device_id or "", time.time())
            self.log(f"Pairing OK: {name or device_id or remote or 'HP'}")
            return token

    def validate_token(self, token: str) -> bool:
        if not token:
            return False
        if not self.pin_required:
            return True
        with self._lock:
            self._prune_tokens()
            return token in self._tokens

    def revoke_token(self, token: str) -> None:
        with self._lock:
            self._tokens.pop(token, None)

    def _prune_tokens(self) -> None:
        now = time.time()
        expired = [t for t, (_, issued) in self._tokens.items() if now - issued > TOKEN_TTL]
        for token in expired:
            self._tokens.pop(token, None)

    # --------------------------------------------------------------- kamera
    def cameras(self) -> list[Camera]:
        with self._lock:
            return list(self._cameras.values())

    def camera(self, slot: int) -> Camera | None:
        with self._lock:
            return self._cameras.get(slot)

    def free_slots(self) -> list[int]:
        with self._lock:
            return [s for s in range(self.max_cameras) if s not in self._cameras]

    def attach(
        self,
        token: str,
        device_id: str,
        name: str,
        remote: str,
        session: str = "",
    ) -> Camera | None:
        """Daftarkan HP ke slot kosong. ``None`` berarti token/ kapasitas gagal."""
        if not self.validate_token(token):
            return None
        with self._lock:
            existing = next(
                (
                    cam
                    for cam in self._cameras.values()
                    if device_id and cam.device_id == device_id
                ),
                None,
            )
            camera = existing if existing is not None else self._make_camera()
            if camera is None:
                return None
            camera.name = name or camera.name or f"HP {camera.slot + 1}"
            camera.device_id = device_id or camera.device_id
            camera.remote = remote or camera.remote
            camera.owner = session or camera.owner
            camera.connected = True
            camera.connected_at = time.time()
            camera.last_frame_at = 0.0
            camera.frames = 0
            camera.jpeg = None
            camera.width = 0
            camera.height = 0
            camera.version += 1
            camera._times.clear()
            camera._bytes.clear()
            if self._active_slot is None:
                self._active_slot = camera.slot
        self.log(f"{camera.name} tersambung ({camera.remote}) di slot {camera.slot + 1}")
        return camera

    def _make_camera(self) -> Camera | None:
        for slot in range(self.max_cameras):
            if slot not in self._cameras:
                camera = Camera(slot=slot)
                self._cameras[slot] = camera
                return camera
        return None

    def detach(self, slot: int, reason: str = "", session: str | None = None) -> None:
        """Lepas kamera. Kalau ``session`` diisi, hanya melepas milik sesi itu."""
        with self._lock:
            current = self._cameras.get(slot)
            if current is not None and session is not None and current.owner != session:
                return
            camera = self._cameras.pop(slot, None)
            if self._active_slot == slot:
                self._active_slot = next(
                    (c.slot for c in sorted(self._cameras.values(), key=lambda c: c.slot)),
                    None,
                )
        if camera is not None:
            suffix = f" ({reason})" if reason else ""
            self.log(f"{camera.name or 'HP'} terputus{suffix}")

    def push_frame(self, slot: int, data: bytes, width: int = 0, height: int = 0) -> bool:
        if not data:
            return False
        now = time.time()
        with self._lock:
            camera = self._cameras.get(slot)
            if camera is None:
                return False
            camera.jpeg = data
            camera.width = int(width or camera.width)
            camera.height = int(height or camera.height)
            camera.frames += 1
            camera.last_frame_at = now
            camera.version += 1
            camera._times.append(now)
            camera._bytes.append((now, len(data)))
            if self._active_slot is None:
                self._active_slot = slot
        return True

    def latest_frame(self, slot: int) -> tuple[bytes | None, int]:
        with self._lock:
            camera = self._cameras.get(slot)
            if camera is None:
                return None, -1
            return camera.jpeg, camera.version

    # ------------------------------------------------------------- seleksi
    @property
    def active_slot(self) -> int | None:
        with self._lock:
            return self._active_slot

    def set_active_slot(self, slot: int | None) -> None:
        with self._lock:
            self._active_slot = slot if slot in self._cameras else None
            name = self._cameras[self._active_slot].name if self._active_slot is not None else "-"
        if slot is not None and self._active_slot is not None:
            self.log(f"Virtual camera memakai {name}")

    def set_mirror(self, value: bool) -> None:
        with self._lock:
            self._mirror = bool(value)

    @property
    def mirror(self) -> bool:
        with self._lock:
            return self._mirror

    def set_zoom(self, value: float) -> float:
        """Atur zoom digital (1x-5x); nilai di luar rentang dijepit."""
        with self._lock:
            self._zoom = clamp_zoom(value)
            return self._zoom

    def zoom_by(self, step: float) -> float:
        """Geser zoom sebesar ``step`` (mis. +0.25) lalu kembalikan nilainya."""
        with self._lock:
            self._zoom = clamp_zoom(round(self._zoom + float(step), 4))
            return self._zoom

    @property
    def zoom(self) -> float:
        with self._lock:
            return self._zoom

    def active_frame(self) -> tuple[bytes | None, int | None]:
        """Frame yang harus dikirim ke virtual camera (slot aktif, fallback apa saja)."""
        with self._lock:
            if self._active_slot is not None:
                camera = self._cameras.get(self._active_slot)
                if camera is not None and camera.jpeg is not None:
                    return camera.jpeg, camera.slot
            for camera in sorted(self._cameras.values(), key=lambda c: c.slot):
                if camera.jpeg is not None:
                    return camera.jpeg, camera.slot
            return None, None

    # ------------------------------------------------------------ snapshot
    def snapshot(self) -> dict:
        now = time.time()
        with self._lock:
            cameras = [c.to_dict(now) for c in sorted(self._cameras.values(), key=lambda c: c.slot)]
            by_slot = {c["slot"]: c for c in cameras}
        upload = round(sum(c["bitrateKbps"] for c in cameras), 1)
        return {
            "maxCameras": self.max_cameras,
            "pin": self._pin,
            "pinRequired": self.pin_required,
            "activeSlot": self._active_slot,
            "mirror": self._mirror,
            "zoom": self._zoom,
            "cameras": cameras,
            "slots": [
                by_slot.get(slot)
                for slot in range(self.max_cameras)
            ],
            "connectedCount": len(cameras),
            "freeSlots": [s for s in range(self.max_cameras) if s not in by_slot],
            "uploadKbps": upload,
        }
