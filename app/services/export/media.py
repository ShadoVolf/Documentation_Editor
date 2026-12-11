"""Чтение изображений без внешних библиотек (шаг 9.2).

Нужно упаковщикам PDF и статического сайта: размеры рисунка, тип
(PNG, JPEG, BMP — как в загрузке скриншотов) и пиксели RGB для PDF
(JPEG в PDF проходит как есть через DCTDecode).
"""
from __future__ import annotations

import struct
import zlib


def image_kind(data: bytes) -> str | None:
    """Тип файла по сигнатуре: png, jpeg или bmp."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    if data.startswith(b"BM"):
        return "bmp"
    return None


def image_info(data: bytes) -> dict | None:
    """Сведения о рисунке: kind, width, height; для JPEG — components."""
    kind = image_kind(data)
    if kind == "png":
        if len(data) < 33 or data[12:16] != b"IHDR":
            return None
        width, height = struct.unpack(">II", data[16:24])
        return {"kind": "png", "width": width, "height": height}
    if kind == "jpeg":
        info = _jpeg_info(data)
        return {"kind": "jpeg", **info} if info else None
    if kind == "bmp":
        info = _bmp_info(data)
        return {"kind": "bmp", **info} if info else None
    return None


def rgb_pixels(data: bytes) -> tuple[int, int, bytes] | None:
    """Пиксели RGB (по 3 байта на точку) для PNG и BMP; JPEG — None."""
    kind = image_kind(data)
    if kind == "png":
        return _png_rgb(data)
    if kind == "bmp":
        return _bmp_rgb(data)
    return None


# ----------------------------------------------------------------------
# PNG
# ----------------------------------------------------------------------
def _png_rgb(data: bytes) -> tuple[int, int, bytes] | None:
    width = height = 0
    bit_depth = color_type = interlace = 0
    palette: dict[int, tuple[int, int, int]] = {}
    transparency: dict[int, int] = {}
    idat = bytearray()
    position = 8
    while position + 8 <= len(data):
        length = struct.unpack(">I", data[position : position + 4])[0]
        chunk = data[position + 4 : position + 8]
        body = data[position + 8 : position + 8 + length]
        if chunk == b"IHDR":
            width, height, bit_depth, color_type = struct.unpack(">IIBB", body[:10])
            interlace = body[12]
        elif chunk == b"PLTE":
            for index in range(len(body) // 3):
                palette[index] = (body[3 * index], body[3 * index + 1], body[3 * index + 2])
        elif chunk == b"tRNS":
            for index, value in enumerate(body):
                if index in palette:
                    transparency[index] = value
        elif chunk == b"IDAT":
            idat += body
        position += 12 + length  # длина + тип + данные + CRC
    if bit_depth != 8 or interlace != 0 or not idat:
        return None
    channels = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}.get(color_type)
    if channels is None or width <= 0 or height <= 0:
        return None
    stride = width * channels
    try:
        raw = zlib.decompress(bytes(idat))
    except zlib.error:
        return None
    if len(raw) < height * (stride + 1):
        return None
    pixels = _unfilter(raw, height, stride, channels)
    out = bytearray(width * height * 3)
    for y in range(height):
        row = y * stride
        for x in range(width):
            at = row + x * channels
            if color_type == 0:  # серый
                value = pixels[at]
                rgb = (value, value, value)
            elif color_type == 2:  # RGB
                rgb = (pixels[at], pixels[at + 1], pixels[at + 2])
            elif color_type == 3:  # палитра
                rgb = palette.get(pixels[at], (0, 0, 0))
                alpha = transparency.get(pixels[at], 255)
                rgb = _blend(rgb, alpha)
            elif color_type == 4:  # серый с альфой
                value = pixels[at]
                rgb = _blend((value, value, value), pixels[at + 1])
            else:  # RGBA
                rgb = _blend(
                    (pixels[at], pixels[at + 1], pixels[at + 2]), pixels[at + 3]
                )
            offset = (y * width + x) * 3
            out[offset : offset + 3] = bytes(rgb)
    return width, height, bytes(out)


def _unfilter(data: bytes, height: int, stride: int, bpp: int) -> bytes:
    """Снять фильтры PNG со строк развёртки (0–4)."""
    out = bytearray()
    previous = bytearray(stride)
    position = 0
    for _row in range(height):
        filter_type = data[position]
        position += 1
        current = bytearray(data[position : position + stride])
        position += stride
        if filter_type == 1:  # Sub
            for x in range(bpp, stride):
                current[x] = (current[x] + current[x - bpp]) & 0xFF
        elif filter_type == 2:  # Up
            for x in range(stride):
                current[x] = (current[x] + previous[x]) & 0xFF
        elif filter_type == 3:  # Average
            for x in range(stride):
                left = current[x - bpp] if x >= bpp else 0
                current[x] = (current[x] + ((left + previous[x]) >> 1)) & 0xFF
        elif filter_type == 4:  # Paeth
            for x in range(stride):
                a = current[x - bpp] if x >= bpp else 0
                b = previous[x]
                c = previous[x - bpp] if x >= bpp else 0
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                predicted = a if (pa <= pb and pa <= pc) else (b if pb <= pc else c)
                current[x] = (current[x] + predicted) & 0xFF
        out += current
        previous = current
    return bytes(out)


def _blend(rgb: tuple[int, int, int], alpha: int) -> tuple[int, int, int]:
    """Смешать с белым фоном: PDF не хранит прозрачность рисунка."""
    if alpha >= 255:
        return rgb
    factor = alpha / 255
    return tuple(round(channel * factor + 255 * (1 - factor)) for channel in rgb)


# ----------------------------------------------------------------------
# JPEG
# ----------------------------------------------------------------------
def _jpeg_info(data: bytes) -> dict | None:
    """Размер и число компонент по маркеру SOF."""
    position = 2
    while position + 4 < len(data):
        if data[position] != 0xFF:
            position += 1
            continue
        marker = data[position + 1]
        if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
            position += 2
            continue
        if position + 4 > len(data):
            return None
        length = struct.unpack(">H", data[position + 2 : position + 4])[0]
        if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
            height = struct.unpack(">H", data[position + 5 : position + 7])[0]
            width = struct.unpack(">H", data[position + 7 : position + 9])[0]
            components = data[position + 9]
            return {"width": width, "height": height, "components": components}
        if marker == 0xDA:  # начало данных: дальше маркеров не будет
            return None
        position += 2 + length
    return None


# ----------------------------------------------------------------------
# BMP
# ----------------------------------------------------------------------
def _bmp_info(data: bytes) -> dict | None:
    if len(data) < 34:
        return None
    width = struct.unpack("<i", data[18:22])[0]
    height = struct.unpack("<i", data[22:26])[0]
    bpp = struct.unpack("<H", data[28:30])[0]
    compression = struct.unpack("<I", data[30:34])[0]
    if compression != 0 or bpp not in (8, 24, 32) or width <= 0:
        return None
    return {"width": width, "height": abs(height), "components": 3}


def _bmp_rgb(data: bytes) -> tuple[int, int, bytes] | None:
    if len(data) < 54:
        return None
    info = _bmp_info(data)
    if info is None:
        return None
    width, height = info["width"], info["height"]
    bpp = struct.unpack("<H", data[28:30])[0]
    pixel_offset = struct.unpack("<I", data[10:14])[0]
    header_size = struct.unpack("<I", data[14:18])[0]
    bottom_up = struct.unpack("<i", data[22:26])[0] > 0

    palette: list[tuple[int, int, int]] = []
    if bpp == 8:
        start = 14 + header_size
        for index in range((pixel_offset - start) // 4):
            entry = data[start + 4 * index : start + 4 * index + 3]
            palette.append((entry[2], entry[1], entry[0]))  # BGR → RGB

    row_size = (width * bpp // 8 + 3) & ~3
    out = bytearray(width * height * 3)
    for y in range(height):
        source_y = (height - 1 - y) if bottom_up else y
        row_start = pixel_offset + source_y * row_size
        if row_start + row_size > len(data):
            return None
        for x in range(width):
            if bpp == 8:
                rgb = palette[data[row_start + x]] if data[row_start + x] < len(palette) else (0, 0, 0)
            elif bpp == 24:
                at = row_start + x * 3
                rgb = (data[at + 2], data[at + 1], data[at])
            else:  # 32 бита: альфа игнорируется
                at = row_start + x * 4
                rgb = (data[at + 2], data[at + 1], data[at])
            offset = (y * width + x) * 3
            out[offset : offset + 3] = bytes(rgb)
    return width, height, bytes(out)


__all__ = ["image_info", "image_kind", "rgb_pixels"]
