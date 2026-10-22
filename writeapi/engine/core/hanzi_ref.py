"""汉字标准笔顺真值（hanzi_data）加载与「标准笔顺参考图」渲染。

hanzi_data/<字>.json 结构：
    {
      "strokes":   [SVG路径 ...],        # 每个笔画的轮廓（顺序即正确笔顺）
      "medians":   [[[x,y], ...], ...],  # 每个笔画的中心线点列（关键点）
      "radStrokes":[索引 ...]            # 部首笔画索引
    }

数据坐标 y 轴向上（0 = 底部）。本模块负责：
- 按字加载真值
- 把 medians 渲染成「标准笔顺参考图」（每个笔画按顺序编号、不同颜色）
供视觉大模型在比对修正阶段对照。
"""

from __future__ import annotations

import base64
import io
import json
from pathlib import Path
from typing import Any, List, Optional

from PIL import Image, ImageDraw

from core.visualizer import find_cjk_font

DATA_DIR = Path(__file__).resolve().parent.parent / "hanzi_data"


# ---------------------------------------------------------------------------
# 加载
# ---------------------------------------------------------------------------
def has_hanzi(char: str) -> bool:
    """判断该字是否有真值数据。"""
    return bool(char) and (DATA_DIR / f"{char}.json").is_file()


def load_hanzi(char: str) -> Optional[dict[str, Any]]:
    """加载单字真值，不存在时返回 None。"""
    if not has_hanzi(char):
        return None
    with (DATA_DIR / f"{char}.json").open("r", encoding="utf-8") as fh:
        return json.load(fh)


def get_medians(char: str) -> List[List[List[float]]]:
    """返回该字每个笔画的中心线点列（顺序即正确笔顺）。"""
    data = load_hanzi(char)
    if not data:
        raise KeyError(f"hanzi_data 中不存在汉字「{char}」的数据。")
    return data.get("medians", [])


def get_stroke_count(char: str) -> int:
    """返回该字的标准笔画数。"""
    return len(get_medians(char))


# ---------------------------------------------------------------------------
# 渲染
# ---------------------------------------------------------------------------
def _jet(t: float) -> tuple[int, int, int]:
    """近似 jet 色带，t ∈ [0,1]。"""
    t = max(0.0, min(1.0, t))
    r = int(255 * min(1.0, max(0.0, 1.5 - abs(4 * t - 3))))
    g = int(255 * min(1.0, max(0.0, 1.5 - abs(4 * t - 2))))
    b = int(255 * min(1.0, max(0.0, 1.5 - abs(4 * t - 1))))
    return (r, g, b)


def _normalize(medians: List[List[List[float]]], size: int) -> List[List[tuple[float, float]]]:
    """把 medians 坐标等比缩放到画布（y 轴翻转，保持宽高比）。"""
    all_pts = [p for s in medians for p in s]
    xs = [p[0] for p in all_pts]
    ys = [p[1] for p in all_pts]
    minx, maxx = min(xs), max(xs)
    miny, maxy = min(ys), max(ys)
    pad = size * 0.06
    spanx = (maxx - minx) or 1.0
    spany = (maxy - miny) or 1.0
    scale = min((size - 2 * pad) / spanx, (size - 2 * pad) / spany)
    ox = (size - spanx * scale) / 2
    oy = (size - spany * scale) / 2

    out: List[List[tuple[float, float]]] = []
    for s in medians:
        pts = []
        for x, y in s:
            px = ox + (x - minx) * scale
            py = oy + (maxy - y) * scale  # y 轴翻转（数据为 y 向上）
            pts.append((px, py))
        out.append(pts)
    return out


def _normalize_stroke(stroke: List[List[float]], cell: int) -> List[tuple[float, float]]:
    """把单笔按自身 bbox 等比放大居中到 cell 内（y 轴翻转）。"""
    xs = [p[0] for p in stroke]
    ys = [p[1] for p in stroke]
    minx, maxx = min(xs), max(xs)
    miny, maxy = min(ys), max(ys)
    pad = cell * 0.15
    spanx = (maxx - minx) or 1.0
    spany = (maxy - miny) or 1.0
    scale = min((cell - 2 * pad) / spanx, (cell - 2 * pad) / spany)
    ox = (cell - spanx * scale) / 2
    oy = (cell - spany * scale) / 2
    return [(ox + (p[0] - minx) * scale, oy + (maxy - p[1]) * scale) for p in stroke]


def _draw_stroke(draw: ImageDraw.ImageDraw, pts: List[tuple[float, float]], ox: float, oy: float, color: tuple, width: int) -> None:
    """在 (ox, oy) 偏移下绘制一条笔画。"""
    if len(pts) == 1:
        px, py = pts[0]
        r = width / 2 + 2
        draw.ellipse([ox + px - r, oy + py - r, ox + px + r, oy + py + r], fill=color)
    else:
        draw.line(
            [(ox + p[0], oy + p[1]) for p in pts],
            fill=color, width=width, joint="curve",
        )


def render_gt_image(char: str, size: int = 512) -> Image.Image:
    """渲染「标准笔顺参考图」：每个笔画按顺序编号、颜色区分。"""
    medians = get_medians(char)
    if not medians:
        raise ValueError(f"「{char}」没有可渲染的笔画数据。")

    pts_list = _normalize(medians, size)
    img = Image.new("RGB", (size, size), (255, 255, 255))
    draw = ImageDraw.Draw(img)
    font = find_cjk_font()
    n = len(pts_list)

    for i, pts in enumerate(pts_list):
        color = _jet(i / (n - 1) if n > 1 else 0.5)
        if len(pts) == 1:
            x, y = pts[0]
            draw.ellipse([x - 5, y - 5, x + 5, y + 5], fill=color)
        else:
            draw.line(pts, fill=color, width=5, joint="curve")
        # 起点圆点 + 笔顺编号
        sx, sy = pts[0]
        draw.ellipse([sx - 7, sy - 7, sx + 7, sy + 7], fill=color, outline=(30, 30, 30), width=2)
        draw.text((sx + 10, sy - 14), str(i + 1), fill=(200, 0, 0), font=font)

    return img


def render_gt_data_uri(char: str, size: int = 512) -> str:
    """渲染标准笔顺参考图为 PNG Base64 Data URI。"""
    img = render_gt_image(char, size)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    encoded = base64.b64encode(buf.getvalue()).decode("ascii")
    return f"data:image/png;base64,{encoded}"


def render_progressive_frames(char: str, size: int = 512) -> List[Image.Image]:
    """渲染「逐笔书写动画帧」：第 k 帧 = 写完前 k 笔后的样子（笔画依次累加）。

    与实心成品字不同，这里每一笔何时出现、长什么样都清晰可见，
    模型的笔画边界信息不再缺失。
    """
    medians = get_medians(char)
    pts_list = _normalize(medians, size)
    n = len(pts_list)
    frames: List[Image.Image] = []
    for k in range(1, n + 1):
        img = Image.new("RGB", (size, size), (255, 255, 255))
        draw = ImageDraw.Draw(img)
        for i in range(k):
            pts = pts_list[i]
            color = _jet(i / (n - 1) if n > 1 else 0.5)
            if len(pts) == 1:
                x, y = pts[0]
                draw.ellipse([x - 5, y - 5, x + 5, y + 5], fill=color)
            else:
                draw.line(pts, fill=color, width=6, joint="curve")
        frames.append(img)
    return frames


def render_progressive_sheet(
    char: str,
    cell: int = 180,
    cols: Optional[int] = None,
    cumulative: bool = True,
) -> Image.Image:
    """把逐笔动画帧拼成一张「过程图」（网格）。

    cumulative=True  : 第 k 格 = 写完前 k 笔（笔顺动画，可看出笔顺）
    cumulative=False : 第 k 格 = 只画第 k 笔（逐笔分离，可看清每笔形状）
    """
    import math

    medians = get_medians(char)
    n = len(medians)
    cols = cols or math.ceil(math.sqrt(n))
    rows = math.ceil(n / cols)
    label_h = 26

    sheet = Image.new("RGB", (cols * cell, rows * (cell + label_h)), (255, 255, 255))
    draw = ImageDraw.Draw(sheet)
    font = find_cjk_font()

    for i in range(n):
        r, c = divmod(i, cols)
        x, y = c * cell, r * (cell + label_h)
        draw.text((x + 4, y + 3), str(i + 1), fill=(200, 0, 0), font=font)

        if cumulative:
            # 整字 bbox 缩放，累计画 1..i 笔
            pts_list = _normalize(medians, cell)
            for j in range(i + 1):
                pts = pts_list[j]
                color = _jet(j / (n - 1) if n > 1 else 0.5)
                _draw_stroke(draw, pts, x, y + label_h, color, width=5)
        else:
            # 逐笔分离：每笔按自身 bbox 放大居中，形状清晰
            pts = _normalize_stroke(medians[i], cell)
            color = _jet(i / (n - 1) if n > 1 else 0.5)
            _draw_stroke(draw, pts, x, y + label_h, color, width=7)
    return sheet


def render_progressive_sheet_data_uri(char: str, cell: int = 180, cols: Optional[int] = None, cumulative: bool = True) -> str:
    """渲染逐笔过程图为 PNG Base64 Data URI。"""
    img = render_progressive_sheet(char, cell=cell, cols=cols, cumulative=cumulative)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    encoded = base64.b64encode(buf.getvalue()).decode("ascii")
    return f"data:image/png;base64,{encoded}"
