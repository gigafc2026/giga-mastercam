"""Tes parsing JPEG dan konversi warna."""

from __future__ import annotations

import io

import numpy as np
import pytest
from PIL import Image

from master.frames import (
    clamp_zoom,
    decode_rgb,
    jpeg_size,
    nv12_from_jpeg,
    rgb_to_nv12,
    zoom_crop,
)


def make_jpeg(width, height, color=(120, 60, 200)):
    buffer = io.BytesIO()
    Image.new("RGB", (width, height), color).save(buffer, "JPEG", quality=90)
    return buffer.getvalue()


def make_centered_image(size=200, center=100):
    """Gambar hitam dengan kotak putih di tengah (untuk menguji crop zoom)."""
    from PIL import ImageDraw

    image = Image.new("RGB", (size, size), (0, 0, 0))
    offset = (size - center) // 2
    ImageDraw.Draw(image).rectangle(
        (offset, offset, offset + center - 1, offset + center - 1), fill=(255, 255, 255)
    )
    return image


def jpeg_of(image, quality=95):
    buffer = io.BytesIO()
    image.save(buffer, "JPEG", quality=quality)
    return buffer.getvalue()


@pytest.mark.parametrize("size", [(64, 48), (1280, 720), (1920, 1080)])
def test_jpeg_size(size):
    assert jpeg_size(make_jpeg(*size)) == size


@pytest.mark.parametrize(
    "value,expected",
    [(0.5, 1.0), (1.0, 1.0), (2.5, 2.5), (99, 5.0), (-3, 1.0), ("x", 1.0), (None, 1.0)],
)
def test_clamp_zoom(value, expected):
    assert clamp_zoom(value) == expected


def test_zoom_crop_crops_center_and_keeps_one_x():
    image = make_centered_image()
    assert zoom_crop(image, 1.0) is image
    cropped = zoom_crop(image, 2.0)
    assert cropped.size == (100, 100)
    assert cropped.getpixel((0, 0))[0] > 200
    assert cropped.getpixel((99, 99))[0] > 200


def test_decode_rgb_zoom_fills_frame_without_letterbox():
    jpeg = jpeg_of(make_centered_image())
    plain = np.asarray(decode_rgb(jpeg, 200, 200))
    zoomed = np.asarray(decode_rgb(jpeg, 200, 200, zoom=3.0))
    assert plain.shape == zoomed.shape == (200, 200, 3)
    assert plain[0, 0].max() < 40  # 1x: pinggir masih hitam
    assert zoomed[0, 0].min() > 200  # 3x: seluruh frame berasal dari tengah putih


def test_nv12_from_jpeg_zoom_keeps_size_and_changes_content():
    jpeg = jpeg_of(make_centered_image())
    plain = nv12_from_jpeg(jpeg, 128, 128)
    zoomed = nv12_from_jpeg(jpeg, 128, 128, zoom=4.0)
    assert len(plain) == len(zoomed) == 128 * 128 * 3 // 2
    y_plain = np.frombuffer(plain[: 128 * 128], dtype=np.uint8).reshape(128, 128)
    y_zoom = np.frombuffer(zoomed[: 128 * 128], dtype=np.uint8).reshape(128, 128)
    assert y_plain[0, 0] <= 20
    assert y_zoom[0, 0] >= 230


def test_jpeg_size_rejects_non_jpeg():
    assert jpeg_size(b"bukan jpeg") == (0, 0)
    assert jpeg_size(b"") == (0, 0)


def test_decode_rgb_letterbox():
    image = np.asarray(decode_rgb(make_jpeg(100, 100, (255, 0, 0)), 320, 180))
    assert image.shape == (180, 320, 3)
    assert image.dtype == np.uint8
    # tengah = isi gambar, pinggir kiri atas = letterbox hitam
    assert tuple(image[90, 160])[0] > 200
    assert tuple(image[0, 0]) == (0, 0, 0)


def test_decode_rgb_mirror():
    jpeg = make_jpeg(64, 64, (255, 0, 0))
    plain = np.asarray(decode_rgb(jpeg, 64, 64))
    mirrored = np.asarray(decode_rgb(jpeg, 64, 64, mirror=True))
    assert plain.shape == mirrored.shape


def test_rgb_to_nv12_length_and_black():
    nv12 = rgb_to_nv12(np.zeros((720, 1280, 3), dtype=np.uint8))
    assert len(nv12) == 1280 * 720 * 3 // 2
    y_plane = np.frombuffer(nv12[: 1280 * 720], dtype=np.uint8)
    chroma = np.frombuffer(nv12[1280 * 720 :], dtype=np.uint8)
    assert y_plane.min() == 16 and y_plane.max() == 16
    assert chroma.min() == 128 and chroma.max() == 128


def test_rgb_to_nv12_white_and_odd_size():
    nv12 = rgb_to_nv12(np.full((480, 854, 3), 255, dtype=np.uint8))
    y_plane = np.frombuffer(nv12[: 854 * 480], dtype=np.uint8)
    assert y_plane.min() >= 234
    with pytest.raises(ValueError):
        rgb_to_nv12(np.zeros((481, 1280, 3), dtype=np.uint8))
