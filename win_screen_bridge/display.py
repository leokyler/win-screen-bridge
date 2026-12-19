"""Decode one caller-supplied display layer, in original frame pixels."""

from __future__ import annotations

from io import BytesIO
import json
import re
from urllib.parse import parse_qs

from PIL import Image, ImageDraw

BODY_LIMITS = {"application/json": 65536, "image/png": 16 * 1024 * 1024}
DEFAULT_TTL = 3000
INDICATOR_COLORS = {"idle": "#94A3B8", "active": "#22C55E", "stopped": "#EF4444"}


def indicator_layer(size: tuple[int, int], state: str) -> Image.Image:
    """A two-pixel inset outline with heavier corners, clipped to the capture."""
    width, height = size
    layer = Image.new("RGBA", size)
    draw = ImageDraw.Draw(layer)
    color = INDICATOR_COLORS[state]
    thin = min(2, width, height)
    draw.rectangle((0, 0, width - 1, height - 1), outline=color, width=thin)
    length = min(18, min(size) // 4)
    thick = min(4, length)
    if thick > thin:
        for x in (0, width - length):
            for y in (0, height - length):
                dx = 0 if x == 0 else length - thick
                dy = 0 if y == 0 else length - thick
                draw.rectangle((x + dx, y, x + dx + thick - 1, y + length - 1), fill=color)
                draw.rectangle((x, y + dy, x + length - 1, y + dy + thick - 1), fill=color)
    return layer


def _integer(value: object, low: int, high: int) -> int:
    if type(value) is not int or not low <= value <= high:
        raise ValueError
    return value


def _draw(body: dict, size: tuple[int, int]) -> Image.Image:
    width, height = size
    if "shapes" in body:
        shapes = body["shapes"]
        if (body.keys() - {"ttl_ms", "shapes"} or not isinstance(shapes, list)
                or not 1 <= len(shapes) <= 128):
            raise ValueError
    else:
        if body.keys() - {"ttl_ms", "x", "y", "color", "stroke"}:
            raise ValueError
        point = {k: v for k, v in body.items() if k != "ttl_ms"}
        shapes = [dict(point, type="point")]

    layer = Image.new("RGBA", size)
    draw = ImageDraw.Draw(layer)
    for shape in shapes:
        if not isinstance(shape, dict):
            raise ValueError
        x = _integer(shape["x"], 0, width - 1)
        y = _integer(shape["y"], 0, height - 1)
        stroke = _integer(shape.get("stroke", 3), 1, 32)
        color = shape.get("color", "#00FF88")
        if not isinstance(color, str) or not re.fullmatch(r"#[0-9a-fA-F]{6}(?:[0-9a-fA-F]{2})?", color):
            raise ValueError
        extra = shape.keys() - {"type", "x", "y", "color", "stroke"}
        if shape["type"] == "point" and not extra:
            box = (max(0, x - 16), max(0, y - 16), min(width - 1, x + 16), min(height - 1, y + 16))
        elif shape["type"] == "rect" and extra == {"width", "height"}:
            w = _integer(shape["width"], 1, width - x)
            h = _integer(shape["height"], 1, height - y)
            box = (x, y, x + w - 1, y + h - 1)
        else:
            raise ValueError
        shortest_side = min(box[2] - box[0], box[3] - box[1]) + 1
        if 2 * stroke >= shortest_side:
            draw.rectangle(box, fill=color)
        else:
            draw.rectangle(box, outline=color, width=stroke)
    return layer


def decode_layer(raw: bytes, content_type: str, query: str,
                 size: tuple[int, int]) -> tuple[Image.Image, int]:
    """Reject stale sizes before decompressing pixels. Never resize an annotation."""
    if size[0] * size[1] > 36_000_000:
        raise ValueError("display_too_large")
    try:
        params = parse_qs(query, keep_blank_values=True, strict_parsing=True, max_num_fields=1)
        ttl = DEFAULT_TTL
        if params:
            value = params["ttl_ms"][0]
            if not value.isascii() or not value.isdecimal():
                raise ValueError
            ttl = _integer(int(value), 1, 60000)
        if content_type == "image/png":
            stream = BytesIO(raw)
            with Image.open(stream, formats=["PNG"]) as png:
                if png.size != size or getattr(png, "is_animated", False):
                    raise ValueError
                png.verify()
            with Image.open(stream, formats=["PNG"]) as png:
                return png.convert("RGBA"), ttl
        body = json.loads(raw.decode("utf-8"))
        if not isinstance(body, dict) or (params and "ttl_ms" in body):
            raise ValueError
        ttl = _integer(body.get("ttl_ms", ttl), 1, 60000)
        return _draw(body, size), ttl
    except (ValueError, TypeError, KeyError, RecursionError, OSError, SyntaxError,
            OverflowError, Image.DecompressionBombError) as exc:
        raise ValueError("invalid_display") from exc
