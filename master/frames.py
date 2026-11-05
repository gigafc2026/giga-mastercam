"""Utilitas frame: baca ukuran JPEG tanpa decode penuh + letterbox ke RGB."""

from __future__ import annotations

import io

from .config import MAX_ZOOM, MIN_ZOOM

SOF_MARKERS = {0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF}


def jpeg_size(data: bytes) -> tuple[int, int]:
    """Kembalikan (lebar, tinggi) dari header JPEG; (0, 0) kalau bukan JPEG."""
    if len(data) < 4 or data[0] != 0xFF or data[1] != 0xD8:
        return 0, 0
    index = 2
    end = len(data)
    while index + 9 < end:
        if data[index] != 0xFF:
            index += 1
            continue
        marker = data[index + 1]
        if marker in (0xD8, 0xD9) or 0xD0 <= marker <= 0xD7 or marker == 0x01:
            index += 2
            continue
        segment = (data[index + 2] << 8) | data[index + 3]
        if marker in SOF_MARKERS:
            height = (data[index + 5] << 8) | data[index + 6]
            width = (data[index + 7] << 8) | data[index + 8]
            return width, height
        index += 2 + segment
    return 0, 0


def clamp_zoom(value) -> float:
    """Batasi faktor zoom ke rentang yang didukung (1×–5×)."""
    try:
        zoom = float(value)
    except (TypeError, ValueError):
        return MIN_ZOOM
    if zoom != zoom:  # NaN
        return MIN_ZOOM
    return max(MIN_ZOOM, min(MAX_ZOOM, zoom))


def zoom_crop(image, zoom: float = 1.0):
    """Crop bagian tengah supaya gambar tampak diperbesar ``zoom`` kali."""
    factor = clamp_zoom(zoom)
    if factor <= MIN_ZOOM:
        return image
    width, height = image.size
    crop_w = max(1, int(round(width / factor)))
    crop_h = max(1, int(round(height / factor)))
    left = (width - crop_w) // 2
    top = (height - crop_h) // 2
    return image.crop((left, top, left + crop_w, top + crop_h))


def decode_rgb(jpeg: bytes, width: int, height: int, mirror: bool = False,
               zoom: float = 1.0):
    """Decode JPEG lalu letterbox ke (width, height) RGB uint8 numpy array."""
    import numpy as np
    from PIL import Image, ImageOps

    with Image.open(io.BytesIO(jpeg)) as image:
        image = zoom_crop(image.convert("RGB"), zoom)
        if mirror:
            image = ImageOps.mirror(image)
        fitted = ImageOps.pad(
            image, (int(width), int(height)), color=(0, 0, 0), method=Image.BILINEAR
        )
        return np.asarray(fitted, dtype=np.uint8)


def rgb_to_nv12(rgb) -> bytes:
    """Konversi RGB uint8 (H, W, 3) ke NV12 bytes sesuai harapan OBS."""
    import numpy as np

    height, width = rgb.shape[:2]
    if width % 2 or height % 2:
        raise ValueError("lebar dan tinggi harus genap")

    luma = rgb.reshape(-1, 3).astype(np.int32) @ np.array([66, 129, 25], dtype=np.int32)
    y_plane = ((luma >> 8) + 16).astype(np.uint8).reshape(height, width)

    wide = rgb.astype(np.int32)
    a = wide[0::2, 0::2]
    b = wide[0::2, 1::2]
    c = wide[1::2, 0::2]
    d = wide[1::2, 1::2]
    r = (a[:, :, 0] + b[:, :, 0] + c[:, :, 0] + d[:, :, 0] + 2) >> 2
    g = (a[:, :, 1] + b[:, :, 1] + c[:, :, 1] + d[:, :, 1] + 2) >> 2
    bl = (a[:, :, 2] + b[:, :, 2] + c[:, :, 2] + d[:, :, 2] + 2) >> 2

    u = (((-38 * r - 74 * g + 112 * bl + 128) >> 8) + 128).astype(np.uint8)
    v = (((112 * r - 94 * g - 18 * bl + 128) >> 8) + 128).astype(np.uint8)

    chroma = np.empty((height // 2, width), dtype=np.uint8)
    chroma[:, 0::2] = u
    chroma[:, 1::2] = v
    return y_plane.tobytes() + chroma.tobytes()


_LIMITED_Y = None
_LIMITED_C = None


def _limited_tables():
    """Tabel konversi full-range (PIL) ke limited-range (16-235 / 16-240)."""
    global _LIMITED_Y, _LIMITED_C
    if _LIMITED_Y is None:
        import numpy as np

        index = np.arange(256, dtype=np.int32)
        _LIMITED_Y = np.clip(((index * 219) // 255) + 16, 0, 255).astype(np.uint8)
        _LIMITED_C = np.clip(
            (((index - 128) * 224) // 255) + 128, 0, 255
        ).astype(np.uint8)
    return _LIMITED_Y, _LIMITED_C


def nv12_from_jpeg(jpeg: bytes, width: int, height: int, mirror: bool = False,
                   zoom: float = 1.0) -> bytes:
    """JPEG -> NV12 siap dikirim ke virtual camera (jalur cepat).

    Konversi warna dilakukan PIL di level C; numpy hanya dipakai untuk
    subsampling chroma 4:2:0, sehingga 720p masih nyaman di 30 fps.
    ``zoom`` memotong bagian tengah gambar sebelum diperbesar, jadi hasilnya
    tetap penuh tanpa letterbox.
    """
    import numpy as np
    from PIL import Image, ImageOps

    with Image.open(io.BytesIO(jpeg)) as image:
        if clamp_zoom(zoom) > MIN_ZOOM:
            image = zoom_crop(image.convert("RGB"), zoom)
        if mirror:
            image = ImageOps.mirror(image)
        if image.size != (width, height):
            image = ImageOps.pad(
                image.convert("RGB"),
                (int(width), int(height)),
                color=(0, 0, 0),
                method=Image.BILINEAR,
            )
        planes = np.asarray(image.convert("YCbCr"), dtype=np.uint8)

    y_table, c_table = _limited_tables()
    y_plane = y_table[planes[:, :, 0]]

    cb = planes[:, :, 1]
    cr = planes[:, :, 2]
    cb = (
        cb[0::2, 0::2].astype(np.uint16)
        + cb[0::2, 1::2]
        + cb[1::2, 0::2]
        + cb[1::2, 1::2]
        + 2
    ) >> 2
    cr = (
        cr[0::2, 0::2].astype(np.uint16)
        + cr[0::2, 1::2]
        + cr[1::2, 0::2]
        + cr[1::2, 1::2]
        + 2
    ) >> 2

    chroma = np.empty((height // 2, width), dtype=np.uint8)
    chroma[:, 0::2] = c_table[cb.astype(np.uint8)]
    chroma[:, 1::2] = c_table[cr.astype(np.uint8)]
    return y_plane.tobytes() + chroma.tobytes()


def black_frame(width: int, height: int):
    import numpy as np

    return np.zeros((int(height), int(width), 3), dtype=np.uint8)
