"""Render a comparison sheet from already saved Sol model outputs only."""

from __future__ import annotations

import json
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, ImageOps


ROOT = Path(__file__).resolve().parent.parent / "output" / "calligraphy_10"
OUTPUT = ROOT / "sol_effect_comparison.png"
FONT_PATH = Path("C:/Windows/Fonts/simhei.ttf")


def ink_crop(image: Image.Image) -> Image.Image:
    rgb = image.convert("RGB")
    pixels = rgb.load()
    xs, ys = [], []
    for y in range(rgb.height):
        for x in range(rgb.width):
            r, g, b = pixels[x, y]
            if max(r, g, b) < 145:
                xs.append(x)
                ys.append(y)
    if not xs:
        return rgb
    pad = 24
    return rgb.crop((max(0, min(xs) - pad), max(0, min(ys) - pad),
                     min(rgb.width, max(xs) + pad + 1),
                     min(rgb.height, max(ys) + pad + 1)))


def main() -> Path:
    rows = []
    for folder in sorted(ROOT.iterdir()):
        if not folder.is_dir():
            continue
        source, preview, result = (folder / "source_upper.png",
                                   folder / "preview.png", folder / "result.json")
        if all(path.is_file() for path in (source, preview, result)):
            data = json.loads(result.read_text(encoding="utf-8"))
            rows.append((data["metadata"]["title"], source, preview))
    if not rows:
        raise RuntimeError("没有完整的 Sol 模型结果可渲染")

    width, row_h = 1380, 390
    sheet = Image.new("RGB", (width, 105 + len(rows) * row_h), "#f5f2ec")
    draw = ImageDraw.Draw(sheet)
    title_font = ImageFont.truetype(str(FONT_PATH), 34)
    label_font = ImageFont.truetype(str(FONT_PATH), 24)
    small_font = ImageFont.truetype(str(FONT_PATH), 18)
    draw.text((42, 24), "Sol 模型调用效果对比", font=title_font, fill="#21362f")
    draw.text((43, 70), "仅使用已保存的图片和轨迹；右侧轨迹图裁去空白以便观察", font=small_font, fill="#65716b")

    for index, (title, source_path, preview_path) in enumerate(rows):
        top = 105 + index * row_h
        draw.rounded_rectangle((25, top + 8, width - 25, top + row_h - 10),
                               radius=20, fill="#ffffff")
        draw.text((50, top + 22), f"{index + 1:02d}  {title}", font=label_font, fill="#21362f")
        draw.text((52, top + 63), "输入字体图片", font=small_font, fill="#65716b")
        draw.text((715, top + 63), "Sol 输出轨迹", font=small_font, fill="#65716b")
        with Image.open(source_path) as source:
            left = ImageOps.contain(source.convert("RGB"), (615, 275), Image.Resampling.LANCZOS)
        with Image.open(preview_path) as preview:
            right = ImageOps.contain(ink_crop(preview), (615, 275), Image.Resampling.LANCZOS)
        sheet.paste(left, (50 + (615 - left.width) // 2, top + 90 + (275 - left.height) // 2))
        sheet.paste(right, (715 + (615 - right.width) // 2, top + 90 + (275 - right.height) // 2))

    sheet.save(OUTPUT)
    return OUTPUT


if __name__ == "__main__":
    print(main())
