"""Render pasted calligraphy trajectories over their source scans.

This is an offline renderer: it does not call a model or read GWrite stroke data.
It applies the same C2 smoothing and 0.5 mm resampling used by the trajectory
pipeline, then writes one annotated preview per input item and a contact sheet.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
VENDOR = ROOT / "vendor"
if VENDOR.is_dir():
    sys.path.insert(0, str(VENDOR))

from PIL import Image, ImageDraw, ImageFont

ENGINE = ROOT / "engine"
sys.path.insert(0, str(ENGINE))
from core.char_coords import (  # noqa: E402
    _smooth_points,
    char_to_actual,
    check_workspace,
    strokes_to_gcode,
)


DEFAULT_INPUT = Path(
    r"C:\Users\yaodehao123\.codex\attachments\483ceb4a-c0dc-44d5-8f70-eb8858910fc6\Pasted text.txt"
)
SOURCE_DIRS = (
    Path(r"D:\K230\fuzi_dataset\artistic_selection\images"),
    Path(r"D:\K230\fuzi_dataset\artistic_selection\fu"),
    Path(r"D:\K230\fuzi_dataset\images"),
)
DEFAULT_OUTPUT = Path(r"D:\K230\output\astra_text_trajectory_preview")
STEP_MM = 0.5
# Match the 24 mm per-character size used by the idiom trajectory pipeline.
CHAR_SIZE_MM = 24.0
PANEL_SIZE = 1180
PANEL_LEFT = 160
PANEL_TOP = 220
CANVAS_SIZE = (1500, 1580)


def font(size: int, bold: bool = False):
    candidates = (
        Path(r"C:\Windows\Fonts\msyhbd.ttc") if bold else Path(r"C:\Windows\Fonts\msyh.ttc"),
        Path(r"C:\Windows\Fonts\simhei.ttf"),
        Path(r"C:\Windows\Fonts\arialbd.ttf") if bold else Path(r"C:\Windows\Fonts\arial.ttf"),
    )
    for candidate in candidates:
        if candidate.is_file():
            try:
                return ImageFont.truetype(str(candidate), size)
            except OSError:
                pass
    return ImageFont.load_default()


def locate_image(name: str) -> Path:
    for directory in SOURCE_DIRS:
        candidate = directory / name
        if candidate.is_file():
            return candidate
    raise FileNotFoundError(f"找不到 metadata.image 对应的图片：{name}")


def z_color(z: float) -> tuple[int, int, int]:
    t = max(0.0, min(1.0, float(z)))
    # Blue at z=0, violet near the midpoint, red at z=1.
    stops = ((38, 105, 225), (150, 65, 195), (226, 55, 48))
    if t <= 0.5:
        a, b, q = stops[0], stops[1], t * 2
    else:
        a, b, q = stops[1], stops[2], (t - 0.5) * 2
    return tuple(round(a[i] + (b[i] - a[i]) * q) for i in range(3))


def smooth_entry(entry: dict) -> tuple[dict, int, int]:
    smoothed_chars = []
    raw_count = 0
    dense_count = 0
    for character in entry.get("characters", []):
        strokes_out = []
        for stroke_index, stroke in enumerate(
            sorted(character.get("strokes", []), key=lambda s: int(s.get("order", 0))), 1
        ):
            source_points = stroke.get("points", [])
            raw_count += len(source_points)
            mm_points = [
                (
                    float(point["x"]) * CHAR_SIZE_MM,
                    (1.0 - float(point["y"])) * CHAR_SIZE_MM,
                    float(point.get("z", 0.0)),
                    float(point.get("v", 0.5)),
                )
                for point in source_points
            ]
            dense = _smooth_points(mm_points, STEP_MM)
            dense_count += len(dense)
            strokes_out.append(
                {
                    "order": int(stroke.get("order", stroke_index)),
                    "stroke_type": str(stroke.get("stroke_type", "")),
                    "input_points": len(source_points),
                    "points": [
                        {
                            "x": round(x / CHAR_SIZE_MM, 6),
                            "y": round(1.0 - y / CHAR_SIZE_MM, 6),
                            "z": round(z, 6),
                            "v": round(v, 6),
                        }
                        for x, y, z, v in dense
                    ],
                }
            )
        smoothed_chars.append(
            {"character": character.get("character", ""), "strokes": strokes_out}
        )
    result = {
        "metadata": {
            **entry.get("metadata", {}),
            "postprocess": "writeapi.core.char_coords._smooth_points",
            "step_mm": STEP_MM,
            "character_size_mm": CHAR_SIZE_MM,
            "z_note": "z is the input estimate interpolated for visualization; machine Z is not calibrated here.",
        },
        "characters": smoothed_chars,
    }
    return result, raw_count, dense_count


def make_gcode(entry: dict) -> tuple[str, int]:
    """Run the same placement, coordinate conversion, smoothing and GCode stages."""
    characters = entry.get("characters", [])
    if not characters:
        raise ValueError("输入没有 characters")
    gap_mm = 5.0
    width_mm = len(characters) * CHAR_SIZE_MM + (len(characters) - 1) * gap_mm
    all_strokes = []
    for char_index, character in enumerate(characters):
        anchor = (-width_mm / 2 + char_index * (CHAR_SIZE_MM + gap_mm), 265.0)
        actual_strokes = char_to_actual(
            character, anchor=anchor, size=CHAR_SIZE_MM,
        )
        for stroke in actual_strokes:
            dense = _smooth_points(stroke["points"], STEP_MM)
            if any(not check_workspace(x, y) for x, y, _, _ in dense):
                raise ValueError(
                    f"字符「{character.get('character', '')}」的轨迹超出机械臂工作区"
                )
            all_strokes.append({
                **stroke,
                "order": len(all_strokes) + 1,
                "stroke_type": f"{character.get('character', '')} {stroke['stroke_type']}",
                "points": dense,
            })
    return strokes_to_gcode(all_strokes, step_mm=0, return_home=False), len(all_strokes)


def render_entry(entry: dict, source_path: Path, smoothed: dict,
                 raw_count: int, dense_count: int, output_path: Path) -> None:
    width, height = CANVAS_SIZE
    image = Image.new("RGB", CANVAS_SIZE, "#faf8f2")
    draw = ImageDraw.Draw(image)

    title_font = font(42, bold=True)
    body_font = font(23)
    small_font = font(18)
    number_font = font(19, bold=True)
    image_name = entry.get("metadata", {}).get("image", source_path.name)
    text = entry.get("metadata", {}).get("char", "")
    stroke_count = sum(len(c["strokes"]) for c in smoothed["characters"])
    draw.text((PANEL_LEFT, 35), f"{text}  ·  {image_name}", fill="#202c2c", font=title_font)
    draw.text(
        (PANEL_LEFT, 105),
        f"笔画 {stroke_count} 段    原始点 {raw_count} → 平滑后 {dense_count} 点    字格 {CHAR_SIZE_MM:g} mm    步长 {STEP_MM:g} mm",
        fill="#52615e", font=body_font,
    )

    source = Image.open(source_path).convert("RGB").resize(
        (PANEL_SIZE, PANEL_SIZE), Image.Resampling.LANCZOS
    )
    # Keep the source legible while allowing the colored trajectory to stand out.
    source = Image.blend(source, Image.new("RGB", source.size, "white"), 0.78)
    image.paste(source, (PANEL_LEFT, PANEL_TOP))
    draw.rectangle(
        (PANEL_LEFT, PANEL_TOP, PANEL_LEFT + PANEL_SIZE, PANEL_TOP + PANEL_SIZE),
        outline="#c9c5bb", width=2,
    )

    label_anchors: list[tuple[float, float]] = []
    for character in smoothed["characters"]:
        for stroke in character["strokes"]:
            points = stroke["points"]
            if len(points) < 2:
                continue
            xy = [
                (PANEL_LEFT + float(p["x"]) * PANEL_SIZE,
                 PANEL_TOP + float(p["y"]) * PANEL_SIZE)
                for p in points
            ]
            for i in range(len(xy) - 1):
                color = z_color((float(points[i]["z"]) + float(points[i + 1]["z"])) / 2)
                draw.line((xy[i], xy[i + 1]), fill=color, width=10)

            sx, sy = xy[0]
            badge_x, badge_y = sx, sy
            min_gap = 46
            if any((badge_x - x) ** 2 + (badge_y - y) ** 2 < min_gap ** 2
                   for x, y in label_anchors):
                candidates = []
                for radius in (30, 42, 54, 66):
                    for dx, dy in ((0, -1), (1, -1), (1, 0), (1, 1),
                                   (0, 1), (-1, 1), (-1, 0), (-1, -1)):
                        cx, cy = sx + dx * radius, sy + dy * radius
                        if not (PANEL_LEFT + 24 <= cx <= PANEL_LEFT + PANEL_SIZE - 24
                                and PANEL_TOP + 24 <= cy <= PANEL_TOP + PANEL_SIZE - 24):
                            continue
                        gap = min((cx - x) ** 2 + (cy - y) ** 2 for x, y in label_anchors)
                        candidates.append((gap, cx, cy))
                    if candidates and max(candidates)[0] >= min_gap ** 2:
                        break
                if candidates:
                    _, badge_x, badge_y = max(candidates)
                    draw.line((sx, sy, badge_x, badge_y), fill="#263d39", width=2)
                    draw.ellipse((sx - 4, sy - 4, sx + 4, sy + 4), fill="#172c2a")
            label_anchors.append((badge_x, badge_y))
            radius = 19
            draw.ellipse((badge_x - radius, badge_y - radius,
                          badge_x + radius, badge_y + radius),
                         fill="#fffdf7", outline="#172c2a", width=3)
            label = str(stroke["order"])
            bounds = draw.textbbox((0, 0), label, font=number_font)
            tw, th = bounds[2] - bounds[0], bounds[3] - bounds[1]
            draw.text((badge_x - tw / 2, badge_y - th / 2 - bounds[1]), label,
                      fill="#172c2a", font=number_font)

    legend_y = PANEL_TOP + PANEL_SIZE + 34
    draw.text((PANEL_LEFT, legend_y), "线色表示输入 z 值（蓝 0 → 紫 0.5 → 红 1）",
              fill="#384743", font=body_font)
    for step in range(0, 201):
        x = PANEL_LEFT + step
        draw.line((x, legend_y + 42, x, legend_y + 58),
                  fill=z_color(step / 200), width=2)
    draw.text((PANEL_LEFT, legend_y + 65), "0", fill="#52615e", font=small_font)
    draw.text((PANEL_LEFT + 92, legend_y + 65), "0.5", fill="#52615e", font=small_font)
    draw.text((PANEL_LEFT + 188, legend_y + 65), "1", fill="#52615e", font=small_font)
    image.save(output_path)


def make_contact_sheet(paths: list[Path], output_path: Path) -> None:
    columns = 3
    tile_w, tile_h = 500, 540
    rows = (len(paths) + columns - 1) // columns
    sheet = Image.new("RGB", (columns * tile_w, rows * tile_h), "#e9e7e0")
    for index, path in enumerate(paths):
        tile = Image.open(path).convert("RGB")
        tile.thumbnail((tile_w - 20, tile_h - 20), Image.Resampling.LANCZOS)
        x = (index % columns) * tile_w + (tile_w - tile.width) // 2
        y = (index // columns) * tile_h + (tile_h - tile.height) // 2
        sheet.paste(tile, (x, y))
    sheet.save(output_path)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=DEFAULT_INPUT)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args()
    entries = json.loads(args.input.read_text(encoding="utf-8-sig"))
    if isinstance(entries, dict):
        entries = [entries]
    args.output.mkdir(parents=True, exist_ok=True)

    summary = []
    previews = []
    for index, entry in enumerate(entries, 1):
        image_name = entry.get("metadata", {}).get("image", f"item_{index}.png")
        source_path = locate_image(image_name)
        smoothed, raw_count, dense_count = smooth_entry(entry)
        stem = Path(image_name).stem
        preview_path = args.output / f"{index:02d}_{stem}_preview.png"
        render_entry(entry, source_path, smoothed, raw_count, dense_count, preview_path)
        dense_path = args.output / f"{index:02d}_{stem}_smoothed.json"
        dense_path.write_text(json.dumps(smoothed, ensure_ascii=False, indent=2), encoding="utf-8")
        gcode_text, gcode_strokes = make_gcode(entry)
        gcode_path = args.output / f"{index:02d}_{stem}_result.gcode"
        gcode_path.write_text(gcode_text, encoding="utf-8")
        previews.append(preview_path)
        summary.append(
            {
                "image": image_name,
                "source": str(source_path),
                "preview": preview_path.name,
                "smoothed_json": dense_path.name,
                "gcode": gcode_path.name,
                "strokes": gcode_strokes,
                "input_points": raw_count,
                "smoothed_points": dense_count,
                "step_mm": STEP_MM,
            }
        )
    contact_path = args.output / "contact_sheet.png"
    make_contact_sheet(previews, contact_path)
    (args.output / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(json.dumps({"output": str(args.output), "items": summary,
                      "contact_sheet": str(contact_path)}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
