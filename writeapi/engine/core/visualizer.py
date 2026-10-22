"""笔迹提取结果可视化渲染。

把结果 dict（characters → strokes → points）渲染成 PNG：
- 笔画线条颜色按「笔画类型」区分
- 线条粗细表示「压力 z」（越粗压力越大 / 墨色越浓）
- 关键点颜色表示「速度 v」（蓝=慢，红=快）
- 绿圈=起笔，红圈=收笔，数字=笔画时序

可被 main.py 自动调用，也可通过 visualize.py 独立调用。
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont

# ---------------------------------------------------------------------------
# 常量
# ---------------------------------------------------------------------------
STROKE_PALETTE: dict[str, tuple[int, int, int]] = {
    "横折钩": (40, 110, 200),
    "横折": (70, 130, 210),
    "横": (40, 120, 220),      # 蓝
    "竖钩": (30, 150, 90),
    "竖": (40, 160, 90),       # 绿
    "撇": (240, 150, 30),      # 橙
    "捺": (150, 90, 210),      # 紫
    "点": (200, 60, 60),       # 红
    "折": (30, 170, 170),      # 青
    "钩": (220, 60, 160),      # 品红
    "提": (140, 120, 40),      # 橄榄
}

CJK_FONT_CANDIDATES: list[str] = [
    "C:/Windows/Fonts/simhei.ttf",        # 黑体（Windows）
    "C:/Windows/Fonts/msyh.ttc",          # 微软雅黑
    "C:/Windows/Fonts/simsun.ttc",        # 宋体
    "/System/Library/Fonts/PingFang.ttc",  # macOS
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",  # Linux
]


# ---------------------------------------------------------------------------
# 工具函数
# ---------------------------------------------------------------------------
def load_result(path: str | Path) -> dict[str, Any]:
    """读取并解析结果 JSON。"""
    with Path(path).open("r", encoding="utf-8") as fh:
        return json.load(fh)


def find_cjk_font() -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    """返回可用的中文字体，找不到时退回默认位图字体。"""
    for p in CJK_FONT_CANDIDATES:
        try:
            return ImageFont.truetype(p, 16)
        except OSError:
            continue
    return ImageFont.load_default()


def type_color(stroke_type: str) -> tuple[int, int, int]:
    """按笔画类型取色；未知类型按内容哈希取色。"""
    # 最长匹配优先，保证「横折钩」优先于「横折」「横」
    for key in sorted(STROKE_PALETTE, key=len, reverse=True):
        if key in stroke_type:
            return STROKE_PALETTE[key]
    digest = hashlib.md5(stroke_type.encode("utf-8")).hexdigest()
    return (int(digest[0:2], 16), int(digest[2:4], 16), int(digest[4:6], 16))


def speed_color(v: float) -> tuple[int, int, int]:
    """速度 v（0-1）映射到 蓝→青→绿→黄→红（近似 jet）。"""
    v = max(0.0, min(1.0, float(v)))
    r = int(255 * min(1.0, max(0.0, 1.5 - abs(4 * v - 3))))
    g = int(255 * min(1.0, max(0.0, 1.5 - abs(4 * v - 2))))
    b = int(255 * min(1.0, max(0.0, 1.5 - abs(4 * v - 1))))
    return (r, g, b)


def catmull_rom(vals: list[float], samples: int = 14) -> list[float]:
    """Catmull-Rom 样条插值，把稀疏点加密成平滑序列。"""
    if len(vals) == 1:
        return list(vals)
    padded = [vals[0]] + list(vals) + [vals[-1]]
    out: list[float] = []
    for i in range(len(vals) - 1):
        p0, p1, p2, p3 = padded[i], padded[i + 1], padded[i + 2], padded[i + 3]
        for t in range(samples):
            tt = t / samples
            v = 0.5 * (
                (2 * p1)
                + (-p0 + p2) * tt
                + (2 * p0 - 5 * p1 + 4 * p2 - p3) * tt * tt
                + (-p0 + 3 * p1 - 3 * p2 + p3) * tt * tt * tt
            )
            out.append(v)
    out.append(vals[-1])
    return out


def z_to_width(z: float) -> int:
    """压力 z（0-1）映射为线宽（像素），1~14。"""
    z = max(0.0, min(1.0, float(z)))
    return max(1, int(round(1 + z * 13)))


# ---------------------------------------------------------------------------
# 渲染
# ---------------------------------------------------------------------------
def render_character(char: dict[str, Any], size: int, font: Any) -> Image.Image:
    """把单个字的全部笔画渲染到一张白底画布上。"""
    canvas = Image.new("RGB", (size, size), (255, 255, 255))
    draw = ImageDraw.Draw(canvas)
    pad = size * 0.06  # 边距

    strokes = char.get("strokes", []) if isinstance(char, dict) else []
    for idx, stroke in enumerate(strokes):
        points = stroke.get("points", []) if isinstance(stroke, dict) else []
        if not points:
            continue
        stroke_type = str(stroke.get("stroke_type", "?"))
        color = type_color(stroke_type)
        order = stroke.get("order", idx + 1)

        xs, ys, zs, vs = [], [], [], []
        for pt in points:
            if not isinstance(pt, dict):
                continue
            if "x" not in pt or "y" not in pt:
                continue
            xs.append(float(pt["x"]))
            ys.append(float(pt["y"]))
            zs.append(float(pt.get("z", 0.5)))
            vs.append(float(pt.get("v", 0.5)))
        if not xs:
            continue

        px = [pad + x * (size - 2 * pad) for x in xs]
        py = [pad + y * (size - 2 * pad) for y in ys]

        # 样条加密，画平滑曲线；线宽随压力变化
        dense_x = catmull_rom(px)
        dense_y = catmull_rom(py)
        dense_z = catmull_rom(zs, samples=14)
        for i in range(len(dense_x) - 1):
            draw.line(
                [(dense_x[i], dense_y[i]), (dense_x[i + 1], dense_y[i + 1])],
                fill=color,
                width=z_to_width(dense_z[i]),
                joint="curve",
            )

        # 关键点：填充圆点，颜色 = 速度 v
        for i in range(len(px)):
            r = 4
            draw.ellipse(
                [px[i] - r, py[i] - r, px[i] + r, py[i] + r],
                fill=speed_color(vs[i]),
                outline=(80, 80, 80),
                width=1,
            )

        # 起笔（绿圈）/ 收笔（红圈）
        draw.ellipse(
            [px[0] - 6, py[0] - 6, px[0] + 6, py[0] + 6],
            outline=(0, 170, 0),
            width=3,
        )
        draw.ellipse(
            [px[-1] - 6, py[-1] - 6, px[-1] + 6, py[-1] + 6],
            outline=(220, 0, 0),
            width=3,
        )

        # 时序编号
        draw.text((px[0] + 10, py[0] - 12), str(order), fill=color, font=font)

    return canvas


def render_legend(unique_types: list[str], font: Any, width: int) -> Image.Image:
    """渲染图例条带。"""
    height = 150
    legend = Image.new("RGB", (width, height), (250, 250, 250))
    draw = ImageDraw.Draw(legend)

    draw.text((12, 8), "图例 / Legend", fill=(20, 20, 20), font=font)

    x, y = 12, 34
    for t in unique_types:
        color = type_color(t)
        draw.rectangle([x, y, x + 16, y + 16], fill=color, outline=(120, 120, 120))
        draw.text((x + 22, y - 1), t, fill=(30, 30, 30), font=font)
        x += 22 + draw.textlength(t, font=font) + 18
        if x > width - 120:
            x = 12
            y += 26

    notes = [
        "线宽 = 压力 z（越粗压力越大）",
        "点色 = 速度 v（蓝=慢 → 红=快）",
        "绿圈 = 起笔，红圈 = 收笔，数字 = 笔顺",
    ]
    ny = y + 30
    for note in notes:
        draw.text((12, ny), note, fill=(60, 60, 60), font=font)
        ny += 24

    return legend


def render_result(data: dict[str, Any], size: int | None = None) -> Image.Image:
    """把整个结果渲染成一张 PIL.Image（画布 + 图例），不落盘。

    参数
    ----
    data : 笔迹提取结果 dict（与 result.json 内容一致）
    size : 每个字的画布边长；None 时取 metadata 的 image_width/height，缺失则 512

    返回
    ----
    渲染完成的 PIL.Image。
    """
    chars = [c for c in data.get("characters", []) if isinstance(c, dict)]
    if not chars:
        raise ValueError("结果中没有 characters 数据。")

    if size is None:
        meta = data.get("metadata", {})
        size = int(meta.get("image_width") or meta.get("image_height") or 512)
    size = max(64, min(int(size), 1200))

    font = find_cjk_font()

    n = len(chars)
    cols = 1 if n == 1 else int(n**0.5) + (1 if int(n**0.5) ** 2 < n else 0)
    rows = (n + cols - 1) // cols

    grid = Image.new("RGB", (cols * size, rows * size), (255, 255, 255))
    for i, char in enumerate(chars):
        canvas = render_character(char, size, font)
        r, c = divmod(i, cols)
        grid.paste(canvas, (c * size, r * size))

    unique_types: list[str] = []
    for char in chars:
        for stroke in char.get("strokes", []):
            t = str(stroke.get("stroke_type", ""))
            if t and t not in unique_types:
                unique_types.append(t)

    legend = render_legend(unique_types, font, grid.width)
    final = Image.new("RGB", (grid.width, grid.height + legend.height), "white")
    final.paste(grid, (0, 0))
    final.paste(legend, (0, grid.height))
    return final


def render_data_uri(data: dict[str, Any], size: int | None = None) -> str:
    """把结果渲染成 PNG 的 Base64 Data URI（用于回传给模型比对）。"""
    img = render_result(data, size)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    encoded = base64.b64encode(buf.getvalue()).decode("ascii")
    return f"data:image/png;base64,{encoded}"


def visualize(data: dict[str, Any], output: str | Path, size: int | None = None) -> Path:
    """把整个结果渲染成一张图并保存。

    参数
    ----
    data   : 笔迹提取结果 dict（与 result.json 内容一致）
    output : 输出 PNG 路径
    size   : 每个字的画布边长；None 时取 metadata 的 image_width/height，缺失则 512

    返回
    ----
    输出文件路径。
    """
    img = render_result(data, size)
    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    img.save(output)
    return output
