"""Keluaran virtual camera di Windows.

Windows tidak menyediakan API user-mode untuk membuat perangkat kamera baru:
setiap "virtual camera" wajib punya driver. Driver gratis yang paling umum
adalah **OBS Virtual Camera** (ikut terpasang saat OBS Studio dipasang).
Modul ini menulis frame ke shared memory yang dibaca driver tersebut, memakai
protokol resmi OBS (plugins/win-dshow/shared-memory-queue.c):

    mapping  : "OBSVirtualCamVideo"
    header   : write_idx, read_idx, state, offsets[3], type, cx, cy, interval
    frame    : NV12, 3 slot bergilir, tiap slot diawali timestamp 32 byte

Kalau OBS Virtual Camera tidak terpasang, aplikasi tetap berjalan dan
melaporkan alasannya lewat :meth:`VirtualCamera.status`.
"""

from __future__ import annotations

import ctypes
import struct
import threading
import time
from ctypes import wintypes
from pathlib import Path

from .config import DEFAULT_OUT_FPS, DEFAULT_OUT_HEIGHT, DEFAULT_OUT_WIDTH
from .frames import nv12_from_jpeg

# Offset field di dalam queue_header (MSVC x64, struct 80 byte).
O_WRITE_IDX = 0
O_READ_IDX = 4
O_STATE = 8
O_OFFSETS = 12
O_TYPE = 24
O_CX = 28
O_CY = 32
O_INTERVAL = 40
HEADER_SIZE = 80
FRAME_HEADER_SIZE = 32
ALIGN = 32

STATE_INVALID = 0
STATE_STARTING = 1
STATE_READY = 2
STATE_STOPPING = 3

MAPPING_NAME = "OBSVirtualCamVideo"

PAGE_READWRITE = 0x04
FILE_MAP_READ = 0x0004
FILE_MAP_ALL_ACCESS = 0xF001F


def _align(value: int, alignment: int = ALIGN) -> int:
    return (value + (alignment - 1)) & ~(alignment - 1)


def _kernel32():
    if not hasattr(ctypes, "WinDLL"):  # pragma: no cover - non-Windows
        raise RuntimeError("virtual camera hanya tersedia di Windows")
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateFileMappingW.restype = wintypes.HANDLE
    k32.CreateFileMappingW.argtypes = [
        wintypes.HANDLE,
        ctypes.c_void_p,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPCWSTR,
    ]
    k32.OpenFileMappingW.restype = wintypes.HANDLE
    k32.OpenFileMappingW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
    k32.MapViewOfFile.restype = ctypes.c_void_p
    k32.MapViewOfFile.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.c_size_t,
    ]
    k32.UnmapViewOfFile.argtypes = [ctypes.c_void_p]
    k32.UnmapViewOfFile.restype = wintypes.BOOL
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    k32.CloseHandle.restype = wintypes.BOOL
    return k32


# Kategori DirectShow "Video Input Device" — tempat driver kamera mendaftar.
DSHOW_VIDEO_INPUT = r"CLSID\{860BB310-5D01-11d0-BD3B-00A0C911CE86}\Instance"

_OBS_INSTALLED: bool | None = None
_OBS_READY: bool | None = None


def list_video_devices() -> list[str]:
    """Nama device kamera DirectShow yang terdaftar (dibaca dari registry)."""
    try:
        import winreg
    except ImportError:  # pragma: no cover - non-Windows
        return []
    names: list[str] = []
    try:
        with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, DSHOW_VIDEO_INPUT) as root:
            subkeys = winreg.QueryInfoKey(root)[0]
            for index in range(subkeys):
                try:
                    subkey = winreg.EnumKey(root, index)
                except OSError:
                    continue
                name = None
                try:
                    with winreg.OpenKey(root, subkey) as instance:
                        for value_name in ("FriendlyName", ""):
                            try:
                                name, _ = winreg.QueryValueEx(instance, value_name)
                                break
                            except OSError:
                                continue
                except OSError:
                    pass
                if name:
                    names.append(str(name))
    except OSError:
        return []
    return names


def obs_virtual_camera_ready() -> bool:
    """True hanya kalau driver 'OBS Virtual Camera' benar-benar terdaftar."""
    global _OBS_READY
    if _OBS_READY is None:
        _OBS_READY = any("OBS Virtual Camera" in name for name in list_video_devices())
    return _OBS_READY


def obs_virtual_camera_installed() -> bool:
    """Deteksi kasar: apakah OBS Studio (sumber driver) terpasang di komputer.

    Driver "OBS Virtual Camera" dipasang bersama OBS Studio, jadi folder
    instalasi OBS dipakai sebagai penanda. Hasilnya di-cache karena UI
    memanggil ini terus-menerus.
    """
    global _OBS_INSTALLED
    if _OBS_INSTALLED is not None:
        return _OBS_INSTALLED
    import os

    candidates = [
        Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "obs-studio",
        Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "obs-studio",
        Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "obs-studio",
    ]
    for path in candidates:
        try:
            if path and path.is_dir():
                _OBS_INSTALLED = True
                return True
        except OSError:
            continue
    _OBS_INSTALLED = False
    return False


class ObsSharedMemory:
    """Penulis satu mapping ``OBSVirtualCamVideo`` (sisi OBS)."""

    def __init__(self, width: int = DEFAULT_OUT_WIDTH, height: int = DEFAULT_OUT_HEIGHT,
                 fps: int = DEFAULT_OUT_FPS) -> None:
        if width % 2 or height % 2:
            raise ValueError("lebar dan tinggi harus genap (format NV12)")
        self.width = int(width)
        self.height = int(height)
        self.fps = int(fps)
        self.interval = int(round(10_000_000 / max(1, fps)))  # 100ns
        self.frame_size = self.width * self.height * 3 // 2

        size = _align(HEADER_SIZE)
        offsets = []
        for _ in range(3):
            offsets.append(size)
            size += self.frame_size + FRAME_HEADER_SIZE
            size = _align(size)
        self.offsets = offsets
        self.total_size = size

        self.error: str | None = None
        self._k32 = None
        self._handle = None
        self._ptr = None
        self._write_idx = 0

    # ------------------------------------------------------------------ buka
    @property
    def opened(self) -> bool:
        return self._ptr is not None

    def open(self) -> bool:
        if self.opened:
            return True
        try:
            self._k32 = _kernel32()
        except RuntimeError as exc:
            self.error = str(exc)
            return False
        try:
            existing = self._k32.OpenFileMappingW(FILE_MAP_READ, False, MAPPING_NAME)
            if existing:
                self._k32.CloseHandle(existing)
                self.error = (
                    "Virtual camera sedang dipakai proses lain (OBS sedang "
                    "mengaktifkan Virtual Camera)."
                )
                return False

            self._handle = self._k32.CreateFileMappingW(
                wintypes.HANDLE(-1),
                None,
                PAGE_READWRITE,
                0,
                self.total_size,
                MAPPING_NAME,
            )
            if not self._handle:
                self.error = f"CreateFileMapping gagal (error {ctypes.get_last_error()})"
                return False
            ptr = self._k32.MapViewOfFile(self._handle, FILE_MAP_ALL_ACCESS, 0, 0, self.total_size)
            if not ptr:
                self.error = f"MapViewOfFile gagal (error {ctypes.get_last_error()})"
                self._k32.CloseHandle(self._handle)
                self._handle = None
                return False
            self._ptr = ptr
            try:
                self._write_header(write_idx=0, read_idx=0, state=STATE_STARTING)
            except Exception as exc:  # pragma: no cover - defensif
                self.error = f"gagal menulis header: {exc}"
                self.close()
                return False
            self.error = None
            return True
        except OSError as exc:  # pragma: no cover - defensif
            self.error = f"shared memory gagal: {exc}"
            return False

    def _poke(self, offset: int, fmt: str, value: int) -> None:
        """Tulis satu field header ke shared memory."""
        data = struct.pack(fmt, value)
        ctypes.memmove(self._ptr + offset, data, len(data))

    def _write_header(self, write_idx: int, read_idx: int, state: int) -> None:
        if not self._ptr:
            return
        self._poke(O_WRITE_IDX, "<I", write_idx & 0xFFFFFFFF)
        self._poke(O_READ_IDX, "<I", read_idx & 0xFFFFFFFF)
        self._poke(O_TYPE, "<I", 0)  # SHARED_QUEUE_TYPE_VIDEO
        self._poke(O_CX, "<I", self.width)
        self._poke(O_CY, "<I", self.height)
        self._poke(O_INTERVAL, "<Q", self.interval)
        for index, offset in enumerate(self.offsets):
            self._poke(O_OFFSETS + index * 4, "<I", offset)
        self._poke(O_STATE, "<I", state)

    # ---------------------------------------------------------------- tulis
    def write(self, nv12: bytes, timestamp_100ns: int | None = None) -> bool:
        if not self.opened:
            return False
        expected = self.frame_size
        if len(nv12) != expected:
            raise ValueError(f"frame NV12 harus {expected} byte, dapat {len(nv12)}")
        self._write_idx += 1
        inc = self._write_idx
        index = inc % 3
        offset = self.offsets[index]
        self._poke(O_WRITE_IDX, "<I", inc & 0xFFFFFFFF)
        stamp = timestamp_100ns if timestamp_100ns is not None else int(time.time_ns() // 100)
        ctypes.memmove(
            self._ptr + offset, struct.pack("<Q", stamp & 0xFFFFFFFFFFFFFFFF), 8
        )
        ctypes.memmove(self._ptr + offset + FRAME_HEADER_SIZE, nv12, expected)
        self._poke(O_READ_IDX, "<I", inc & 0xFFFFFFFF)
        self._poke(O_STATE, "<I", STATE_READY)
        return True

    def close(self) -> None:
        if self._ptr and self._handle:
            try:
                self._poke(O_STATE, "<I", STATE_STOPPING)
            except Exception:  # pragma: no cover
                pass
        if self._ptr and self._k32:
            try:
                self._k32.UnmapViewOfFile(self._ptr)
            except Exception:  # pragma: no cover
                pass
            self._ptr = None
        if self._handle and self._k32:
            try:
                self._k32.CloseHandle(self._handle)
            except Exception:  # pragma: no cover
                pass
            self._handle = None


class VirtualCamera:
    """Thread yang mengalirkan kamera aktif dari :class:`Hub` ke virtual camera."""

    def __init__(
        self,
        hub,
        width: int = DEFAULT_OUT_WIDTH,
        height: int = DEFAULT_OUT_HEIGHT,
        fps: int = DEFAULT_OUT_FPS,
        enabled: bool = True,
        backend: ObsSharedMemory | None = None,
    ) -> None:
        self.hub = hub
        self.width = int(width)
        self.height = int(height)
        self.fps = max(1, int(fps))
        self.enabled = bool(enabled)
        self._backend = backend
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._lock = threading.Lock()

        self.error: str | None = None
        self.running = False
        self.frames = 0
        self.fps_actual = 0.0
        self.source_slot: int | None = None
        # Frame hitam (Y=16, UV=128) langsung, tanpa perlu konversi.
        self._black_nv12: bytes = b"\x10" * (self.width * self.height) + b"\x80" * (
            self.width * self.height // 2
        )

    # ----------------------------------------------------------------- status
    def status(self) -> dict:
        return {
            "enabled": self.enabled,
            "available": self.running,
            "backend": "obs-virtual-camera",
            "size": f"{self.width}x{self.height}@{self.fps}",
            "frames": self.frames,
            "fps": round(self.fps_actual, 1),
            "sourceSlot": self.source_slot,
            "error": self.error,
            "driverInstalled": obs_virtual_camera_ready(),
            "obsInstalled": obs_virtual_camera_installed(),
            "driverHint": None if self.running else _DRIVER_HINT,
        }

    # ------------------------------------------------------------------ mulai
    def start(self) -> bool:
        if not self.enabled:
            self.error = "Virtual camera dimatikan (--no-vcam)."
            return False
        if self.running:
            return True
        backend = self._backend or ObsSharedMemory(self.width, self.height, self.fps)
        if not backend.open():
            self.error = backend.error or "virtual camera tidak bisa dibuka"
            self._backend = backend
            return False
        self._backend = backend
        self.error = None
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="giga-mastercam-vcam", daemon=True)
        self._thread.start()
        self.running = True
        self.hub.log(f"Virtual camera aktif: {self.width}x{self.height} @ {self.fps}fps")
        return True

    def stop(self, timeout: float = 3.0) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=timeout)
            self._thread = None
        if self._backend is not None:
            self._backend.close()
        self.running = False
        self.fps_actual = 0.0

    def restart(self) -> bool:
        self.stop()
        return self.start()

    # ------------------------------------------------------------------- loop
    def _loop(self) -> None:
        assert self._backend is not None
        last_version = -1
        nv12: bytes | None = None
        last_slot: int | None = None
        last_zoom = -1.0
        window_start = time.perf_counter()
        window_frames = 0
        next_at = time.perf_counter()

        while not self._stop.is_set():
            jpeg, slot = self.hub.active_frame()
            zoom = self.hub.zoom
            version = -1
            if slot is not None:
                _, version = self.hub.latest_frame(slot)

            if slot is not None and (
                version != last_version or slot != last_slot or zoom != last_zoom
            ):
                try:
                    nv12 = nv12_from_jpeg(
                        jpeg, self.width, self.height, mirror=self.hub.mirror, zoom=zoom
                    )
                    last_version = version
                    last_slot = slot
                    last_zoom = zoom
                    with self._lock:
                        self.source_slot = slot
                except Exception as exc:  # pragma: no cover - frame rusak
                    self.hub.log(f"Frame tidak bisa diproses: {exc}")
                    nv12 = None

            if nv12 is None:
                nv12 = self._black_nv12

            try:
                self._backend.write(nv12)
            except Exception as exc:  # pragma: no cover
                self.error = f"gagal menulis frame: {exc}"
                break

            window_frames += 1
            self.frames += 1
            now = time.perf_counter()
            elapsed = now - window_start
            if elapsed >= 1.0:
                self.fps_actual = window_frames / elapsed
                window_frames = 0
                window_start = now

            next_at += 1.0 / self.fps
            delay = next_at - time.perf_counter()
            if delay > 0:
                self._stop.wait(delay)
            else:
                next_at = time.perf_counter()

        self.running = False


_DRIVER_HINT = (
    "Butuh driver OBS Virtual Camera: pasang OBS Studio (gratis), buka sekali, "
    "klik 'Start Virtual Camera', lalu tutup OBS. Setelah itu Giga MasterCam "
    "bisa mengisi 'OBS Virtual Camera' tanpa OBS berjalan."
)
