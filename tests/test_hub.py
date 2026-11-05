"""Tes registry kamera + token pairing."""

from __future__ import annotations

import threading

import pytest

from master.hub import Hub


def test_pin_pairing_and_tokens():
    hub = Hub(pin="123456")
    assert hub.pair("000000", "dev", "HP", "10.0.0.2") is None
    token = hub.pair("123456", "dev", "HP", "10.0.0.2")
    assert token and hub.validate_token(token)
    assert not hub.validate_token("salah")
    hub.new_pin()
    assert not hub.validate_token(token)


def test_max_eight_cameras():
    hub = Hub(pin="111111")
    cameras = []
    for index in range(8):
        token = hub.pair("111111", f"dev{index}", f"HP {index}", "10.0.0.2")
        camera = hub.attach(token, f"dev{index}", f"HP {index}", "10.0.0.2")
        assert camera is not None
        cameras.append(camera)
    assert [c.slot for c in cameras] == list(range(8))

    token = hub.pair("111111", "dev9", "HP 9", "10.0.0.2")
    assert hub.attach(token, "dev9", "HP 9", "10.0.0.2") is None
    assert len(hub.cameras()) == 8


def test_push_frame_and_snapshot():
    hub = Hub(pin="222222")
    token = hub.pair("222222", "dev", "HP", "10.0.0.5")
    camera = hub.attach(token, "dev", "HP", "10.0.0.5")
    assert camera is not None
    assert hub.push_frame(camera.slot, b"\xff\xd8jpegdata", 1280, 720) is True

    jpeg, version = hub.latest_frame(camera.slot)
    assert jpeg == b"\xff\xd8jpegdata"
    assert version > 0

    snap = hub.snapshot()
    assert snap["connectedCount"] == 1
    assert snap["slots"][camera.slot]["width"] == 1280
    assert snap["slots"][camera.slot]["hasVideo"] is True
    assert snap["slots"][1] is None
    assert snap["activeSlot"] == camera.slot


def test_detach_frees_slot_and_respects_session():
    hub = Hub(pin="333333")
    token = hub.pair("333333", "dev", "HP", "10.0.0.6")
    camera = hub.attach(token, "dev", "HP", "10.0.0.6", session="a")
    assert camera is not None

    hub.detach(camera.slot, "sesi lama", session="b")
    assert hub.camera(camera.slot) is not None

    hub.detach(camera.slot, "sesi ini", session="a")
    assert hub.camera(camera.slot) is None
    assert hub.free_slots() == list(range(8))
    assert hub.active_slot is None


def test_reconnect_reuses_slot():
    hub = Hub(pin="444444")
    token = hub.pair("444444", "dev", "HP", "10.0.0.7")
    first = hub.attach(token, "dev", "HP", "10.0.0.7", session="s1")
    assert first is not None
    hub.push_frame(first.slot, b"x" * 10, 640, 480)

    second = hub.attach(token, "dev", "HP", "10.0.0.8", session="s2")
    assert second is not None
    assert second.slot == first.slot
    assert hub.camera(second.slot).frames == 0
    assert len(hub.cameras()) == 1


def test_active_frame_falls_back_to_any_camera():
    hub = Hub(pin="555555")
    token = hub.pair("555555", "dev", "HP", "10.0.0.9")
    camera = hub.attach(token, "dev", "HP", "10.0.0.9")
    assert camera is not None
    hub.set_active_slot(None)
    assert hub.active_frame() == (None, None)
    hub.push_frame(camera.slot, b"\xff\xd8a", 320, 240)
    jpeg, slot = hub.active_frame()
    assert jpeg == b"\xff\xd8a"
    assert slot == camera.slot


def test_zoom_is_clamped_and_reported():
    hub = Hub(pin="888888")
    assert hub.zoom == 1.0
    assert hub.snapshot()["zoom"] == 1.0
    assert hub.zoom_by(0.25) == 1.25
    assert hub.zoom_by(10) == 5.0
    assert hub.zoom_by(-10) == 1.0
    assert hub.set_zoom(2.5) == 2.5
    assert hub.set_zoom(99) == 5.0
    assert hub.set_zoom(0.2) == 1.0


def test_hub_is_thread_safe():
    hub = Hub(pin="666666")
    token = hub.pair("666666", "dev", "HP", "10.0.0.10")
    camera = hub.attach(token, "dev", "HP", "10.0.0.10")
    assert camera is not None

    def worker():
        for _ in range(200):
            hub.push_frame(camera.slot, b"\xff\xd8x" * 20, 640, 360)
            hub.snapshot()

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert hub.camera(camera.slot).frames == 800


@pytest.mark.parametrize("limit", [1, 3, 8])
def test_custom_capacity(limit):
    hub = Hub(max_cameras=limit, pin="777777")
    for index in range(limit):
        token = hub.pair("777777", f"d{index}", "", "")
        assert hub.attach(token, f"d{index}", "", "") is not None
    token = hub.pair("777777", "extra", "", "")
    assert hub.attach(token, "extra", "", "") is None
    assert len(hub.cameras()) == limit
