"""Headless versions of the original GUI's stage previews, plus exact GCode path."""

from __future__ import annotations

import re
from pathlib import Path

from PIL import Image, ImageDraw

from core.char_coords import _smooth_points
from showcase import depth_map_size, render_depth_map


def render_raw_strokes(result: dict, size: int = 512) -> Image.Image:
    image = Image.new("RGB", (size, size), "white")
    draw = ImageDraw.Draw(image)
    for char in result.get("characters", []):
        for stroke in char.get("strokes", []):
            points = stroke.get("points", [])
            if not points:
                continue
            xy = [(float(p["x"]) * size, float(p["y"]) * size) for p in points]
            if len(xy) > 1:
                draw.line(xy, fill=(150, 150, 150), width=1)
            for (x, y), point in zip(xy, points):
                radius = max(2, int(1 + float(point["z"]) * 6))
                draw.ellipse((x-radius, y-radius, x+radius, y+radius), fill=(210, 0, 0))
    return image


def render_smooth_strokes(result: dict, step_mm: float, size: int = 512) -> Image.Image:
    image = Image.new("RGB", (size, size), "white")
    draw = ImageDraw.Draw(image)
    # Same 100 mm character size as run.py's arc defaults and original gui.py.
    step_norm = step_mm / 100.0
    for char in result.get("characters", []):
        for stroke in char.get("strokes", []):
            points = stroke.get("points", [])
            if not points:
                continue
            values = [(float(p["x"]), float(p["y"]), float(p["z"]), float(p.get("v", .5))) for p in points]
            smooth = _smooth_points(values, step_norm)
            xy = [(p[0] * size, p[1] * size) for p in smooth]
            for index in range(len(xy) - 1):
                width = max(1, int(1 + smooth[index][2] * 10))
                draw.line((xy[index], xy[index + 1]), fill=(20, 20, 20), width=width, joint="curve")
            if len(xy) == 1:
                x, y = xy[0]
                draw.ellipse((x-2, y-2, x+2, y+2), fill=(20, 20, 20))
    return image


WORD = re.compile(r"([XYZ])(-?\d+(?:\.\d+)?)")


def render_gcode_path(gcode: str, mode: str, size: int = 640) -> Image.Image:
    image = Image.new("RGB", (size, size), "white")
    draw = ImageDraw.Draw(image)
    margin = 36
    if mode == "arc":
        scale = (size - 2 * margin) / 760.0
        def xy(x: float, y: float):
            return size / 2 + x * scale, size / 2 - y * scale
        for radius in (230, 380):
            r = radius * scale
            draw.arc((size/2-r, size/2-r, size/2+r, size/2+r), 180, 360, fill=(180, 190, 185), width=2)
        draw.line((xy(-380, 0), xy(380, 0)), fill=(180, 190, 185), width=2)
    else:
        scale = (size - 2 * margin) / 120.0
        def xy(x: float, y: float):
            return margin + x * scale, size - margin - y * scale
        draw.rectangle((margin, margin, size-margin, size-margin), outline=(180, 190, 185), width=2)
    x = y = z = 0.0
    for line in gcode.splitlines():
        code = line.split(";", 1)[0].strip()
        if not (code.startswith("G0 ") or code.startswith("G1 ")):
            continue
        words = {key: float(value) for key, value in WORD.findall(code)}
        nx, ny, nz = words.get("X", x), words.get("Y", y), words.get("Z", z)
        if code.startswith("G0 ") and ("X" in words or "Y" in words) and (nx, ny) != (0, 0):
            px, py = xy(nx, ny)
            draw.ellipse((px-3, py-3, px+3, py+3), fill=(210, 0, 0))
        if code.startswith("G1 ") and ("X" in words or "Y" in words) and nz <= 0:
            draw.line((xy(x, y), xy(nx, ny)), fill=(25, 35, 30), width=2, joint="curve")
        x, y, z = nx, ny, nz
    return image


def render_stage_images(result: dict, job_dir: Path, gcode_mode: str, step_mm: float) -> None:
    raw = job_dir / "result_raw.png"
    smooth = job_dir / "result_smooth.png"
    final = job_dir / "result_path.png"
    depth = job_dir / "result_depth.png"
    with Image.open(job_dir / "input.png") as source:
        source_size = source.size
    expected_depth_size = depth_map_size(source_size)
    refresh_depth = not depth.is_file()
    if not refresh_depth:
        with Image.open(depth) as existing:
            refresh_depth = existing.size != expected_depth_size
    if refresh_depth:
        render_depth_map(result, source_size).save(depth)
    if not raw.is_file():
        render_raw_strokes(result).save(raw)
    if not smooth.is_file():
        render_smooth_strokes(result, step_mm).save(smooth)
    gcode_file = job_dir / "result.gcode"
    if gcode_file.is_file() and not final.is_file():
        render_gcode_path(gcode_file.read_text(encoding="utf-8"), gcode_mode).save(final)
