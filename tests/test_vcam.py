"""Tes virtual camera OBS: protokol shared memory diuji dengan pembaca terpisah.

Pembaca di bawah ini meniru driver OBS (plugins/win-dshow/shared-memory-queue.c):
membuka mapping yang sama lewat Win32, lalu menghitung offset frame sendiri dari
cx/cy. Jadi tes ini memverifikasi layout header dan isi frame, bukan sekadar
"tidak error".
"""

from __future__ import annotations

import ctypes
import io
import os
import struct
import time
from ctypes import wintypes

import numpy as np
import pytest
from PIL import Image

from master import vcam as vcam_module
from master.frames import rgb_to_nv12
from master.vcam import (
    ObsSharedMemory,
    VirtualCamera,
    list_video_devices,
    obs_virtual_camera_ready,
)

pytestmark = pytest.mark.skipif(os.name != "nt", reason="virtual camera hanya di Windows")

FILE_MAP_READ = 0x0004


class ObsReader:
    """Sisi pembaca (driver DirectShow OBS)."""

    def __init__(self, name: str = "OBSVirtualCamVideo") -> None:
        self.k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self.k32.OpenFileMappingW.restype = wintypes.HANDLE
        self.k32.OpenFileMappingW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
        self.k32.MapViewOfFile.restype = ctypes.c_void_p
        self.k32.MapViewOfFile.argtypes = [
            wintypes.HANDLE,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.DWORD,
            ctypes.c_size_t,
        ]
        self.k32.UnmapViewOfFile.argtypes = [ctypes.c_void_p]
        self.k32.CloseHandle.argtypes = [wintypes.HANDLE]
        self.name = name
        self.handle = self.k32.OpenFileMappingW(FILE_MAP_READ, False, name)
        if not self.handle:
            raise AssertionError(f"mapping {name} tidak ada (error {ctypes.get_last_error()})")
        self.ptr = self.k32.MapViewOfFile(self.handle, FILE_MAP_READ, 0, 0, 0)
        if not self.ptr:
            raise AssertionError("MapViewOfFile gagal")

    def header(self) -> dict:
        raw = ctypes.string_at(self.ptr, 80)  # sizeof(queue_header)
        write_idx, read_idx, state = struct.unpack_from("<III", raw, 0)
        offsets = struct.unpack_from("<III", raw, 12)
        queue_type, cx, cy = struct.unpack_from("<III", raw, 24)
        interval = struct.unpack_from("<Q", raw, 40)[0]
        return {
            "write_idx": write_idx,
            "read_idx": read_idx,
            "state": state,
            "offsets": offsets,
            "type": queue_type,
            "cx": cx,
            "cy": cy,
            "interval": interval,
        }

    def frame(self) -> bytes:
        header = self.header()
        index = header["read_idx"] % 3
        size = header["cx"] * header["cy"] * 3 // 2
        return ctypes.string_at(self.ptr + header["offsets"][index] + 32, size)

    def timestamp(self) -> int:
        header = self.header()
        index = header["read_idx"] % 3
        return struct.unpack("<Q", ctypes.string_at(self.ptr + header["offsets"][index], 8))[0]

    def close(self) -> None:
        self.k32.UnmapViewOfFile(self.ptr)
        self.k32.CloseHandle(self.handle)


@pytest.fixture()
def writer():
    instance = ObsSharedMemory(320, 180, 30)
    assert instance.open(), instance.error
    yield instance
    instance.close()
    time.sleep(0.05)


def test_offsets_match_obs_layout(writer):
    reader = ObsReader()
    try:
        header = reader.header()
        frame_size = 320 * 180 * 3 // 2
        size = (80 + 31) & ~31  # sizeof(queue_header) diratakan ke 32
        expected = []
        for _ in range(3):
            expected.append(size)
            size += frame_size + 32
            size = (size + 31) & ~31

        assert header["offsets"] == tuple(expected)
        assert header["cx"] == 320 and header["cy"] == 180
        assert header["type"] == 0
        assert header["interval"] == int(round(10_000_000 / 30))
        assert header["state"] == vcam_module.STATE_STARTING
        assert writer.total_size == size
    finally:
        reader.close()


def test_write_sets_ready_and_payload(writer):
    nv12 = rgb_to_nv12(np.full((180, 320, 3), 200, dtype=np.uint8))
    assert writer.write(nv12, timestamp_100ns=123456)
    writer.write(nv12, timestamp_100ns=123458)

    reader = ObsReader()
    try:
        header = reader.header()
        assert header["state"] == vcam_module.STATE_READY
        assert header["write_idx"] == 2
        assert header["read_idx"] == 2
        assert reader.frame() == nv12
        assert reader.timestamp() == 123458
    finally:
        reader.close()


def test_second_writer_refused(writer):
    other = ObsSharedMemory(320, 180, 30)
    assert other.open() is False
    assert "dipakai" in (other.error or "")


def test_close_sets_stopping(writer):
    nv12 = rgb_to_nv12(np.zeros((180, 320, 3), dtype=np.uint8))
    writer.write(nv12)
    reader = ObsReader()
    try:
        writer.close()
        assert reader.header()["state"] == vcam_module.STATE_STOPPING
    finally:
        reader.close()


def test_video_device_enumeration_matches_driver_check():
    devices = list_video_devices()
    assert isinstance(devices, list)
    assert all(isinstance(name, str) for name in devices)
    assert obs_virtual_camera_ready() == any("OBS Virtual Camera" in n for n in devices)


class StubHub:
    def __init__(self, jpeg: bytes) -> None:
        self.jpeg = jpeg
        self.mirror = False
        self.zoom = 1.0
        self.messages: list[str] = []

    def active_frame(self):
        return self.jpeg, 0

    def latest_frame(self, slot):
        return self.jpeg, 1

    def log(self, text: str) -> None:
        self.messages.append(text)


def test_virtual_camera_thread_feeds_driver():
    buffer = io.BytesIO()
    Image.new("RGB", (160, 90), (10, 200, 40)).save(buffer, "JPEG")
    hub = StubHub(buffer.getvalue())

    camera = VirtualCamera(hub, width=320, height=180, fps=30)
    assert camera.start(), camera.error
    try:
        time.sleep(0.4)
        assert camera.status()["available"] is True
        assert camera.frames > 0
        reader = ObsReader()
        try:
            header = reader.header()
            assert header["state"] == vcam_module.STATE_READY
            assert header["cx"] == 320 and header["cy"] == 180
            assert len(reader.frame()) == 320 * 180 * 3 // 2
        finally:
            reader.close()
    finally:
        camera.stop()

    assert camera.status()["available"] is False
