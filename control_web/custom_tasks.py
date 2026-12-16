"""Convert a generated trajectory into a checked paper-zero writing task."""
from __future__ import annotations

import hashlib
import json
import math
from xml.sax.saxutils import escape

from dexarm.gcode_loader import Settings, compile_gcode


RAIL_PITCH_MM = 120
PEN_LIFT_MM = 16
BOX_HALF_WIDTH_MM = 55
BOX_HALF_HEIGHT_MM = 50


def build_custom_task(text: str, raw: bytes) -> tuple[str, bytes, dict, bytes]:
    if not isinstance(text, str) or not 1 <= len(text) <= 8:
        raise ValueError("自定义书写内容无效。")
    if len(raw) > 2_000_000:
        raise ValueError("轨迹文件过大。")
    trajectory = json.loads(raw)
    if trajectory.get("coordinate_system") != "arc":
        raise ValueError("轨迹坐标系不受机械臂支持。")
    characters = trajectory.get("characters")
    if not isinstance(characters, list) or len(characters) != len(text):
        raise ValueError("轨迹字数与书写内容不一致。")
    characters_strokes = []
    stroke_count = 0
    for expected, character in zip(text, characters):
        if character.get("character") != expected or not isinstance(character.get("strokes"), list):
            raise ValueError("轨迹字序不正确。")
        char_strokes = []
        for stroke in character["strokes"]:
            source = stroke.get("points")
            if not isinstance(source, list) or not 2 <= len(source) <= 10_000:
                raise ValueError("轨迹笔画无效。")
            points = []
            for point in source:
                if not isinstance(point, (list, tuple)) or len(point) != 4:
                    raise ValueError("轨迹点格式无效。")
                x, y, _, speed = (float(value) for value in point)
                if not all(math.isfinite(value) for value in (x, y, speed)):
                    raise ValueError("轨迹包含无效坐标。")
                points.append((x, y, max(0.0, min(1.0, speed))))
            char_strokes.append(points)
            stroke_count += 1
        if not char_strokes:
            raise ValueError("有文字缺少可书写笔画。")
        characters_strokes.append(char_strokes)
    if stroke_count > 500:
        raise ValueError("轨迹笔画数无效。")

    lines = ["; 自定义书写；逐字放大，E轴每字前进120mm，Z0=纸面", "G21", "G90", "M82",
             f"G1 Z{PEN_LIFT_MM} F600"]
    drawn = 0
    layout = []
    scales = []
    for char_index, strokes in enumerate(characters_strokes):
        xs = [point[0] for stroke in strokes for point in stroke]
        ys = [point[1] for stroke in strokes for point in stroke]
        mid_x, mid_y = (min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2
        width, height = max(xs) - min(xs), max(ys) - min(ys)
        if width <= 0 or height <= 0:
            raise ValueError("文字轨迹没有可放大的二维范围。")
        scale = min(2 * BOX_HALF_WIDTH_MM / width, 2 * BOX_HALF_HEIGHT_MM / height)
        scales.append(round(scale, 5))

        def xy(point):
            return (round((point[0] - mid_x) * scale, 3),
                    round(300 + (point[1] - mid_y) * scale, 3))

        if char_index:
            lines.extend((f"G1 Z{PEN_LIFT_MM} F1200", "G1 X0 Y300 F3000",
                          f"G1 E{char_index * RAIL_PITCH_MM} F900"))
        char_layout = []
        for stroke in strokes:
            transformed = [xy(point) for point in stroke]
            char_layout.append(transformed)
            x0, y0 = transformed[0]
            lines.extend((f"G1 X{x0:.3f} Y{y0:.3f} F3000", "G1 Z0 F500"))
            previous = (x0, y0)
            for point, target in zip(stroke[1:], transformed[1:]):
                distance = math.dist(previous, target)
                if distance == 0:
                    continue
                count = math.ceil(distance / 0.4)
                feed = round(600 + point[2] * 1200)
                for index in range(1, count + 1):
                    x = round(previous[0] + (target[0] - previous[0]) * index / count, 3)
                    y = round(previous[1] + (target[1] - previous[1]) * index / count, 3)
                    lines.append(f"G1 X{x:.3f} Y{y:.3f} F{feed}")
                    drawn += 1
                previous = target
            lines.append(f"G1 Z{PEN_LIFT_MM} F1200")
        layout.append(char_layout)
    if drawn == 0:
        raise ValueError("轨迹没有可书写线段。")
    lines.append("G1 X0 Y300 F3000")
    if len(text) > 1:
        lines.append("G1 E0 F900")
    lines.append("M400")
    payload = ("\n".join(lines) + "\n").encode("utf-8")
    digest = hashlib.sha256(payload).hexdigest()
    task_id = "custom-" + hashlib.sha256(text.encode("utf-8") + payload).hexdigest()[:32]
    initial = (0.0, 300.0, 16.0, 0.0)
    travel = RAIL_PITCH_MM * (len(text) - 1)
    _, summary = compile_gcode(payload.decode("utf-8"), Settings(
        paper_z=0, initial=initial, e_min=0, e_max=travel or 1, workspace="batch_couplet"))
    if math.dist(summary["final_xyze"], initial) > 0.001:
        raise ValueError("书写任务没有返回起点。")
    plan = {"schema": 1, "task_id": task_id, "text": text, "kind": "custom",
            "coordinate_system": "paper_zero", "gcode_file": "task.gcode",
            "gcode_sha256": digest, "return_to_origin": True,
            "workspace": "batch_couplet", "initial_work_xyze": initial,
            "rail_required_travel_mm": travel, "rail_origin_work_mm": 0, "paper_z": 0,
            "rail_pitch_mm": RAIL_PITCH_MM, "source_scales": scales,
            "custom_layout_version": 2}
    return task_id, payload, plan, _preview_svg(text, layout)


def _preview_svg(text: str, layout: list) -> bytes:
    columns = min(4, len(text))
    rows = math.ceil(len(text) / columns)
    cells = []
    for index, strokes in enumerate(layout):
        left, top = (index % columns) * 220, (index // columns) * 230
        cells.append(f'<rect x="{left + 10}" y="{top + 12}" width="200" height="200" '
                     'rx="8" fill="#fffdf8" stroke="#bccdc1"/>')
        cells.append(f'<text x="{left + 20}" y="{top + 226}" font-size="13" fill="#35584b">'
                     f'{escape(text[index])} · E {index * RAIL_PITCH_MM} mm</text>')
        for stroke in strokes:
            coords = [(left + 20 + (x + BOX_HALF_WIDTH_MM) * 180 / (2 * BOX_HALF_WIDTH_MM),
                       top + 202 - (y - (300 - BOX_HALF_HEIGHT_MM)) * 180 / (2 * BOX_HALF_HEIGHT_MM))
                      for x, y in stroke]
            path = ' '.join(('M' if i == 0 else 'L') + f'{x:.1f},{y:.1f}'
                            for i, (x, y) in enumerate(coords))
            cells.append(f'<path d="{path}" fill="none" stroke="#244b3c" '
                         'stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"/>')
    svg = (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {columns * 220} {rows * 230}" '
           f'role="img" aria-label="{escape(text)}的实际书写轨迹">' + ''.join(cells) + '</svg>')
    return svg.encode('utf-8')
