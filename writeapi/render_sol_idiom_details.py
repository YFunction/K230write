"""Render one large, pressure-coloured, stroke-numbered image per saved Sol idiom.

This reads existing result.json files only. It does not call any model.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
from showcase import _color, _smooth_stroke  # noqa: E402

OUTPUT_ROOT = ROOT.parent / "output" / "calligraphy_10"
FONT_PATH = Path("C:/Windows/Fonts/simhei.ttf")
WIDTH, HEIGHT = 2560, 900
CELL, GAP, LEFT, TOP = 550, 50, 105, 220
INNER_PAD = 28


def label_position(start: tuple[float, float], used: list[tuple[float, float]],
                   box: tuple[int, int, int, int]) -> tuple[float, float]:
    x, y = start
    left, top, right, bottom = box
    candidates = ((24, -25), (-24, -25), (24, 25), (-24, 25),
                  (0, -34), (0, 34), (37, 0), (-37, 0))
    ranked = []
    for dx, dy in candidates:
        lx = min(right - 24, max(left + 24, x + dx))
        ly = min(bottom - 24, max(top + 24, y + dy))
        separation = min((abs(lx - ux) + abs(ly - uy) for ux, uy in used), default=1000)
        ranked.append((separation, lx, ly))
    _, lx, ly = max(ranked)
    used.append((lx, ly))
    return lx, ly


def render_one(path: Path) -> Path:
    result = json.loads(path.read_text(encoding="utf-8"))
    characters = result.get("characters", [])
    if len(characters) != 4 or result.get("metadata", {}).get("model") != "astra/gpt-6.1-sol":
        raise ValueError(f"不是完整的 Sol 成语结果：{path}")
    title = result["metadata"]["title"]
    image = Image.new("RGB", (WIDTH, HEIGHT), "#f8f6f0")
    draw = ImageDraw.Draw(image)
    title_font = ImageFont.truetype(str(FONT_PATH), 55)
    info_font = ImageFont.truetype(str(FONT_PATH), 26)
    char_font = ImageFont.truetype(str(FONT_PATH), 35)
    number_font = ImageFont.truetype(str(FONT_PATH), 22)
    draw.text((105, 40), f"{title} · Sol 轨迹", font=title_font, fill="#273d36")
    draw.text((107, 113), "颜色表示模型估计的 z 给进深浅；圆圈数字表示整组成语的笔画顺序",
              font=info_font, fill="#65716b")

    # Color key: shallow blue -> mid ochre -> deep red.
    legend_left, legend_top, legend_width = 1650, 120, 650
    for i in range(legend_width):
        z = i / (legend_width - 1)
        draw.line((legend_left + i, legend_top, legend_left + i, legend_top + 16),
                  fill=_color(z), width=1)
    draw.text((legend_left - 100, legend_top - 5), "浅 0", font=info_font, fill="#50655f")
    draw.text((legend_left + legend_width + 15, legend_top - 5), "1 深", font=info_font, fill="#50655f")

    number = 0
    labels = []
    for char_index, character in enumerate(characters):
        x0 = LEFT + char_index * (CELL + GAP)
        box = (x0, TOP, x0 + CELL, TOP + CELL)
        draw.rounded_rectangle(box, radius=15, fill="#ffffff", outline="#e1ddd2", width=2)
        draw.text((x0 + 12, TOP - 51), f"{character['character']} · {len(character['strokes'])} 笔",
                  font=char_font, fill="#3a5148")
        used_positions = []
        for stroke in character["strokes"]:
            points = stroke.get("points", [])
            if not points:
                continue
            number += 1
            coords = [
                (x0 + INNER_PAD + float(p["x"]) * (CELL - 2 * INNER_PAD),
                 TOP + INNER_PAD + float(p["y"]) * (CELL - 2 * INNER_PAD),
                 max(0., min(1., float(p.get("z", .5)))))
                for p in points
            ]
            smooth = _smooth_stroke(coords)
            for a, b in zip(smooth, smooth[1:]):
                draw.line((a[0], a[1], b[0], b[1]),
                          fill=_color((a[2] + b[2]) / 2), width=8, joint="curve")
            start = (coords[0][0], coords[0][1])
            pos = label_position(start, used_positions, box)
            labels.append((number, start, pos))

    for number, start, (lx, ly) in labels:
        draw.line((start[0], start[1], lx, ly), fill="#808b84", width=2)
        draw.ellipse((lx - 19, ly - 19, lx + 19, ly + 19),
                     fill="#ffffff", outline="#263a32", width=3)
        draw.text((lx, ly - 1), str(number), anchor="mm", font=number_font, fill="#263a32")

    draw.text((107, 802), f"共 {number} 个模型笔画单元  ·  数据：{path.name}",
              font=info_font, fill="#65716b")
    output = path.with_name("sol_depth_order_large.png")
    image.save(output)
    return output


def main() -> None:
    outputs = []
    for path in sorted(OUTPUT_ROOT.glob("*/result.json")):
        result = json.loads(path.read_text(encoding="utf-8"))
        if result.get("metadata", {}).get("model") == "astra/gpt-6.1-sol":
            outputs.append(render_one(path))
    if not outputs:
        raise RuntimeError("没有完整的 Sol 成语结果")
    for path in outputs:
        print(path)


if __name__ == "__main__":
    main()
