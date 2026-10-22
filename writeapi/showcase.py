"""Image assets and depth visualization for the simplified showcase page."""

from __future__ import annotations

import math
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent
ASSETS = ROOT / "static" / "idioms"
BRUSH_FONT = ROOT / "fonts" / "DuanNingCaoShu-2.ttf"
PRESETS = (
    ("longfeifengwu", "龙飞凤舞", "笔势舒展，轻重交错"),
    ("xingyunliushui", "行云流水", "连贯流动，自然起落"),
    ("yitihecheng", "一气呵成", "一气贯通，收放有度"),
    ("bizuolongshe", "笔走龙蛇", "纵横疾徐，线条有力"),
)


def preset_items() -> list[dict[str, str]]:
    return [
        {"id": key, "text": text, "note": note,
         "preview": f"/static/idioms/{key}-source.png"}
        for key, text, note in PRESETS
    ]


def preset_source(key: str) -> Path | None:
    if key not in {item[0] for item in PRESETS}:
        return None
    return ASSETS / f"{key}-source.png"


def _font(size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(str(BRUSH_FONT), size)


def _color(depth: float) -> tuple[int, int, int]:
    """Cool blue for shallow pressure, warm red for deep pressure."""
    depth = max(0.0, min(1.0, depth))
    stops = ((0.0, (69, 163, 185)), (0.5, (224, 174, 82)), (1.0, (172, 65, 52)))
    for (start, a), (end, b) in zip(stops, stops[1:]):
        if depth <= end:
            t = (depth - start) / (end - start)
            return tuple(round(x + (y - x) * t) for x, y in zip(a, b))
    return stops[-1][1]


def _depth_scale(source_size: tuple[int, int], padding: int) -> float:
    source_width, source_height = source_size
    if source_width <= 0 or source_height <= 0:
        raise ValueError("输入图片尺寸无效")
    return min((1200 - 2 * padding) / source_width,
               (800 - 2 * padding) / source_height)


def depth_map_size(source_size: tuple[int, int], padding: int = 44) -> tuple[int, int]:
    """Keep the source image's x/y scale equal while fitting the result panel."""
    source_width, source_height = source_size
    scale = _depth_scale(source_size, padding)
    return (round(source_width * scale) + 2 * padding,
            round(source_height * scale) + 2 * padding)


def _smooth_stroke(coords: list[tuple[float, float, float]]):
    """Sample a rounded path through the model's original keypoints.

    Bezier handles are limited by both neighbouring segment lengths, so a
    short segment cannot create a large loop at a sharp turn. Depth is kept
    on the original keypoint intervals.
    """
    if len(coords) < 2:
        return coords
    lengths = [math.hypot(b[0] - a[0], b[1] - a[1])
               for a, b in zip(coords, coords[1:])]
    handles = []
    for index, point in enumerate(coords):
        if index == 0:
            dx, dy = coords[1][0] - point[0], coords[1][1] - point[1]
            handle_length = lengths[0] / 3
        elif index == len(coords) - 1:
            dx, dy = point[0] - coords[index - 1][0], point[1] - coords[index - 1][1]
            handle_length = lengths[-1] / 3
        else:
            before, after = lengths[index - 1], lengths[index]
            if before < 1e-6 or after < 1e-6:
                dx = dy = 0.0
            else:
                dx = (point[0] - coords[index - 1][0]) / before + (coords[index + 1][0] - point[0]) / after
                dy = (point[1] - coords[index - 1][1]) / before + (coords[index + 1][1] - point[1]) / after
            handle_length = min(before, after) * .35
        magnitude = math.hypot(dx, dy)
        handles.append((dx * handle_length / magnitude, dy * handle_length / magnitude)
                       if magnitude > 1e-6 else (0.0, 0.0))

    sampled = [coords[0]]
    for index, (a, b) in enumerate(zip(coords, coords[1:])):
        x0, y0, z0 = a
        x3, y3, z3 = b
        x1, y1 = x0 + handles[index][0], y0 + handles[index][1]
        x2, y2 = x3 - handles[index + 1][0], y3 - handles[index + 1][1]
        count = max(1, math.ceil(lengths[index] / 2.5))
        for step in range(1, count + 1):
            t = step / count
            s = 1 - t
            sampled.append((s**3*x0 + 3*s*s*t*x1 + 3*s*t*t*x2 + t**3*x3,
                            s**3*y0 + 3*s*s*t*y1 + 3*s*t*t*y2 + t**3*y3,
                            z0 + (z3 - z0) * t))
    return sampled


def render_depth_map(result: dict, source_size: tuple[int, int]) -> Image.Image:
    """Draw rounded model paths at the source image's width/height ratio."""
    padding = 44
    width, height = depth_map_size(source_size, padding)
    scale = _depth_scale(source_size, padding)
    content_width, content_height = source_size[0] * scale, source_size[1] * scale
    image = Image.new("RGB", (width, height), (251, 249, 243))
    draw = ImageDraw.Draw(image)
    for x in range(0, width, 64):
        draw.line((x, 0, x, height), fill=(234, 232, 224), width=1)
    for y in range(0, height, 64):
        draw.line((0, y, width, y), fill=(234, 232, 224), width=1)
    stroke_width = max(5, round(min(content_width, content_height) * 0.012))
    label_size = max(16, min(24, round(min(content_width, content_height) * 0.052)))
    label_font = _font(label_size)
    stroke_number = 0
    for character in result.get("characters", []):
        for stroke in character.get("strokes", []):
            points = stroke.get("points", [])
            if not points:
                continue
            stroke_number += 1
            coords = [
                (padding + float(p["x"]) * content_width,
                 padding + float(p["y"]) * content_height,
                 max(0.0, min(1.0, float(p.get("z", .5)))))
                for p in points
            ]
            smooth_coords = _smooth_stroke(coords)
            for a, b in zip(smooth_coords, smooth_coords[1:]):
                depth = (a[2] + b[2]) / 2
                draw.line(((a[0], a[1]), (b[0], b[1])),
                          fill=_color(depth), width=stroke_width, joint="curve")
            if len(coords) == 1:
                x, y, z = coords[0]
                draw.ellipse((x-4, y-4, x+4, y+4), fill=_color(z))
            x, y, _ = coords[0]
            order = str(stroke_number)
            radius = max(12, round(label_size * .75) + (len(order) - 1) * 3)
            draw.ellipse((x-radius, y-radius, x+radius, y+radius),
                         fill=(255, 255, 255), outline=(43, 56, 52), width=2)
            draw.text((x, y-1), order, anchor="mm", font=label_font, fill=(34, 45, 42))
    if stroke_number == 0:
        raise ValueError("模型结果没有可渲染的笔画点")
    return image


def _render_source(text: str) -> Image.Image:
    image = Image.new("RGB", (1120, 360), (249, 245, 235))
    draw = ImageDraw.Draw(image)
    draw.rectangle((18, 18, 1102, 342), outline=(213, 203, 187), width=2)
    font = _font(220)
    for index, char in enumerate(text):
        draw.text((146 + index*275, 179), char, font=font, anchor="mm", fill=(39, 45, 40))
    return image


def ensure_preset_assets() -> None:
    ASSETS.mkdir(parents=True, exist_ok=True)
    for item in preset_items():
        source = ASSETS / f"{item['id']}-source.png"
        if not source.is_file():
            _render_source(item["text"]).save(source)
