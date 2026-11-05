"""Tes UI desktop: layout benar-benar dibangun dan satu siklus refresh jalan."""

from __future__ import annotations

import io

import pytest

tk = pytest.importorskip("tkinter")
pytest.importorskip("PIL")

from PIL import Image  # noqa: E402

from master.hub import Hub  # noqa: E402
from master.ui import MasterWindow  # noqa: E402


class StubVcam:
    enabled = True

    def __init__(self) -> None:
        self.error = None
        self.running = True
        self.driver_installed = True

    def status(self) -> dict:
        return {
            "enabled": self.enabled,
            "available": self.running,
            "backend": "obs-virtual-camera",
            "size": "1280x720@30",
            "frames": 12,
            "fps": 29.4,
            "sourceSlot": 0,
            "error": self.error,
            "driverInstalled": self.driver_installed,
            "driverHint": None,
        }


class StubServer:
    def __init__(self, hub: Hub) -> None:
        self.hub = hub

    def urls(self) -> dict:
        return {
            "app": "https://192.168.1.10:8443/",
            "ws": "wss://192.168.1.10:8444/ws",
            "ip": "192.168.1.10",
            "httpPort": 8443,
            "wsPort": 8444,
            "secure": True,
        }


def jpeg(width=160, height=90) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (width, height), (30, 90, 200)).save(buffer, "JPEG")
    return buffer.getvalue()


@pytest.fixture()
def tk_root_available():
    try:
        probe = tk.Tk()
    except tk.TclError:
        pytest.skip("tidak ada display untuk Tk")
    probe.destroy()


def test_window_builds_and_refreshes(tk_root_available):
    hub = Hub(pin="123456")
    token = hub.pair("123456", "dev", "HP Tes", "192.168.1.20")
    camera = hub.attach(token, "dev", "HP Tes", "192.168.1.20")
    assert camera is not None
    hub.push_frame(camera.slot, jpeg(), 160, 90)

    window = MasterWindow(hub, StubServer(hub), StubVcam())
    try:
        window.root.update()
        window._tick()
        window.root.update()

        tile = window.tiles[0]
        assert tile.version == camera.version
        assert tile.photo is not None
        assert "HP Tes" in tile.name_label.cget("text")
        assert "VC" in tile.name_label.cget("text")
        assert "160×90" in tile.stat_label.cget("text")
        assert window.pin_label.cget("text") == "123456"
        assert "8443" in window.url_label.cget("text")
        assert "menulis frame" in window.vcam_label.cget("text")
        assert "OBS Virtual Camera" in window.vcam_label.cget("text")
        assert window.tiles[1].photo is None

        window.select_slot(0)
        assert hub.active_slot == camera.slot
    finally:
        window.root.destroy()


def test_zoom_controls_change_factor_and_preview(tk_root_available):
    hub = Hub(pin="135790")
    token = hub.pair("135790", "dev", "HP Tes", "192.168.1.21")
    camera = hub.attach(token, "dev", "HP Tes", "192.168.1.21")
    assert camera is not None
    hub.push_frame(camera.slot, jpeg(), 160, 90)

    window = MasterWindow(hub, StubServer(hub), StubVcam())
    try:
        window.root.update()
        window._tick()
        assert window.zoom_label.cget("text") == "1×"

        window.zoom_in()
        window._tick()
        assert hub.zoom == 1.25
        assert window.zoom_label.cget("text") == "1.25×"

        window.zoom_in()
        window._tick()
        assert hub.zoom == 1.5
        assert window.tiles[camera.slot].zoom == 1.5

        window.zoom_out()
        window.zoom_out()
        window._tick()
        assert hub.zoom == 1.0

        hub.set_zoom(2.0)
        window.reset_zoom()
        assert hub.zoom == 1.0
    finally:
        window.root.destroy()


def test_tile_shows_placeholder_when_empty(tk_root_available):
    hub = Hub(pin="654321")
    window = MasterWindow(hub, StubServer(hub), StubVcam())
    try:
        window.root.update()
        tile = window.tiles[7]
        assert tile.photo is None
        text = tile.canvas.itemcget(tile.placeholder, "text")
        assert "Slot 8" in text
        assert "kosong" in tile.stat_label.cget("text")
    finally:
        window.root.destroy()


def test_missing_driver_is_warned(tk_root_available):
    hub = Hub(pin="999888")
    vcam = StubVcam()
    vcam.driver_installed = False
    window = MasterWindow(hub, StubServer(hub), vcam)
    try:
        window.root.update()
        window._tick()
        text = window.vcam_label.cget("text")
        assert "menulis frame" in text
        assert "DRIVER OBS" in text
    finally:
        window.root.destroy()


def test_vcam_error_is_shown(tk_root_available):
    hub = Hub(pin="111222")
    vcam = StubVcam()
    vcam.running = False
    vcam.error = "butuh OBS Virtual Camera"
    window = MasterWindow(hub, StubServer(hub), vcam)
    try:
        window.root.update()
        window._tick()
        assert "belum aktif" in window.vcam_label.cget("text")
        assert "OBS" in window.vcam_label.cget("text")
    finally:
        window.root.destroy()
