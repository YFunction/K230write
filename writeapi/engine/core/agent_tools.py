"""书法描摹 Agent 的工具定义与实时渲染画布。

给具备 function calling 能力的视觉大模型（如 GPT-6 Astra）提供 5 个工具，
让模型像书法家一样「一笔一笔」重建图片中的字，每加一笔都实时渲染对比图回传：

- start_stroke : 开新笔画
- add_points   : 给当前笔画追加关键点，并立即渲染回传截图（实时渲染）
- render       : 显式请求截图（不改变数据，用于重新端详对照）
- end_stroke   : 结束当前笔画并标注笔画类型
- finish       : 确认全部笔画完成，输出最终结果

TracingCanvas 维护描摹状态（笔画、点、类型、置信度），并把「原图 + 当前重建」
渲染成一张左右对比图，让模型每个步骤都能看到自己的进展、对照原图自我修正。
"""

from __future__ import annotations

import base64
import io
from dataclasses import dataclass, field
from typing import Any, List, Optional

from PIL import Image, ImageDraw, ImageFont

from core.visualizer import catmull_rom


# ---------------------------------------------------------------------------
# 工具 schema（OpenAI function calling 格式）
# ---------------------------------------------------------------------------
TOOLS: List[dict] = [
    {
        "type": "function",
        "function": {
            "name": "start_stroke",
            "description": "开新笔画：画每一笔之前必须先调用它。若上一笔还没 end_stroke，会自动先结束上一笔。",
            "parameters": {
                "type": "object",
                "properties": {
                    "hint_type": {
                        "type": "string",
                        "description": "你预估这一笔的笔画类型（仅作记录，最终以 end_stroke 的 stroke_type 为准）。",
                    }
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "add_points",
            "description": (
                "给当前笔画追加关键点并立即重新渲染给你看。为节省费用，请一次传入「这一整笔」"
                "的全部关键点（楷书每笔通常 3~15 个点），严禁逐点调用。点按起笔→收笔顺序排列。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "points": {
                        "type": "array",
                        "description": "关键点数组，每项 {x,y,z,v}；x/y 归一化到 0-1（左上角原点，y 向下），z=压力 0-1，v=速度 0-1。",
                        "items": {
                            "type": "object",
                            "properties": {
                                "x": {"type": "number", "description": "横坐标 0-1"},
                                "y": {"type": "number", "description": "纵坐标 0-1"},
                                "z": {"type": "number", "description": "压力 0-1"},
                                "v": {"type": "number", "description": "速度 0-1"},
                            },
                            "required": ["x", "y", "z", "v"],
                        },
                    }
                },
                "required": ["points"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "render",
            "description": "重新渲染当前进度并返回截图（不改变任何数据）。当你需要再端详一眼当前重建以对照原图时调用。",
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "end_stroke",
            "description": "结束当前笔画并给出这一笔的最终笔画类型与置信度。之后才能开下一笔。",
            "parameters": {
                "type": "object",
                "properties": {
                    "stroke_type": {
                        "type": "string",
                        "description": "这一笔的标准笔画类型：点/横/竖/撇/捺/提/横折/竖折/横撇/竖钩/横钩/斜钩/卧钩/弯钩/横折钩/竖折折钩 等",
                    },
                    "confidence": {"type": "number", "description": "对笔画类型判断的置信度 0-1"},
                },
                "required": ["stroke_type"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "finish",
            "description": "确认所有笔画已画完，结束描摹，输出最终结果。",
            "parameters": {
                "type": "object",
                "properties": {
                    "reason": {"type": "string", "description": "简述为什么认为画完了（例如：已画完 13 笔并逐笔对齐原图）"},
                },
                "required": [],
            },
        },
    },
]


# ---------------------------------------------------------------------------
# 笔画与画布
# ---------------------------------------------------------------------------
@dataclass
class Stroke:
    """一条正在描摹 / 已完成的笔画。"""

    points: List[dict] = field(default_factory=list)
    stroke_type: str = ""
    confidence: float = 0.0
    hint_type: str = ""


def _clamp01(v: Any) -> float:
    """把任意数值夹到 [0,1]。"""
    try:
        return max(0.0, min(1.0, float(v)))
    except (TypeError, ValueError):
        return 0.5


def _normalize_point(p: Any) -> dict:
    """校验并归一化一个关键点。"""
    if not isinstance(p, dict):
        raise ValueError(f"点必须是对象，得到 {type(p).__name__}。")
    if "x" not in p or "y" not in p:
        raise ValueError(f"点缺少 x/y 字段：{p}")
    return {
        "x": _clamp01(p.get("x")),
        "y": _clamp01(p.get("y")),
        "z": _clamp01(p.get("z", 0.5)),
        "v": _clamp01(p.get("v", 0.5)),
    }


def _font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    """加载小号中文字体，失败退回默认位图字体。"""
    for p in ("C:/Windows/Fonts/simhei.ttf", "C:/Windows/Fonts/msyh.ttc", "C:/Windows/Fonts/simsun.ttc"):
        try:
            return ImageFont.truetype(p, size)
        except OSError:
            continue
    return ImageFont.load_default()


def image_to_data_uri(img: Image.Image) -> str:
    """把 PIL.Image 编码为 PNG Data URI。"""
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


class TracingCanvas:
    """描摹状态 + 实时渲染对比图。"""

    def __init__(
        self,
        original: Image.Image,
        feedback_size: int = 512,
        character: str = "",
        gt_image: Optional[Image.Image] = None,
        dark_bg: bool = False,
    ) -> None:
        self.original = original.convert("L")
        self.feedback_size = int(feedback_size)
        self.character = character
        self.gt_image = gt_image
        self.dark_bg = dark_bg
        self.strokes: List[Stroke] = []
        self.current: Optional[Stroke] = None

    # -- 状态操作 ----------------------------------------------------------
    def start_stroke(self, hint_type: str = "") -> dict:
        """开新笔画；若上一笔未结束则自动收尾。"""
        self._auto_close()
        self.current = Stroke(hint_type=hint_type or "")
        return {"stroke_index": len(self.strokes) + 1}

    def add_points(self, points: List[dict]) -> dict:
        """给当前笔画追加点（自动开笔）。"""
        if self.current is None:
            self.start_stroke()
        for p in points:
            self.current.points.append(_normalize_point(p))
        return {
            "stroke_index": len(self.strokes) + 1,
            "point_count": len(self.current.points),
            "total_points": sum(len(s.points) for s in self.strokes) + len(self.current.points),
        }

    def end_stroke(self, stroke_type: str, confidence: float = 0.0) -> dict:
        """结束当前笔画并标注类型。"""
        if self.current is None or not self.current.points:
            raise ValueError("当前没有进行中的笔画，请先 start_stroke 并 add_points。")
        self.current.stroke_type = stroke_type or "未分类"
        self.current.confidence = _clamp01(confidence)
        self.strokes.append(self.current)
        self.current = None
        return {"finished_stroke_index": len(self.strokes), "stroke_type": self.strokes[-1].stroke_type}

    def _auto_close(self) -> None:
        """把未结束的当前笔画自动收尾（类型回退 hint_type 或「未分类」）。"""
        if self.current is not None and self.current.points:
            self.current.stroke_type = self.current.stroke_type or self.current.hint_type or "未分类"
            self.strokes.append(self.current)
        self.current = None

    def finish(self) -> dict:
        """收尾并组装最终结果。"""
        self._auto_close()
        return self.to_result()

    def to_result(self) -> dict:
        """把已描摹的笔画组装成与项目一致的 result dict。"""
        self._auto_close()
        strokes = [
            {
                "stroke_type": s.stroke_type or "未分类",
                "order": i + 1,
                "confidence": round(s.confidence, 3),
                "points": s.points,
            }
            for i, s in enumerate(self.strokes)
        ]
        conf = (sum(s.confidence for s in self.strokes) / len(self.strokes)) if self.strokes else 0.0
        return {
            "characters": [{"character": self.character, "strokes": strokes}],
            "metadata": {
                "image_width": self.original.width,
                "image_height": self.original.height,
                "total_strokes": len(strokes),
                "analysis_confidence": round(conf, 3),
                "style": "楷书",
                "source": "agent-trace",
            },
        }

    # -- 渲染 --------------------------------------------------------------
    def render_feedback(self) -> Image.Image:
        """渲染「原图 | 重建 | (可选)真值参考」的对比图。"""
        S = self.feedback_size
        margin = 6
        caption_h = 24

        panels = [self._render_original(S), self._render_reconstruction(S)]
        labels = ["原图", f"重建（{len(self.strokes)} 笔）"]
        if self.gt_image is not None:
            panels.append(self._render_gt(S))
            labels.append("标准笔顺参考")

        n = len(panels)
        canvas = Image.new("RGB", (n * S + (n - 1) * margin, caption_h + S), (245, 245, 245))
        draw = ImageDraw.Draw(canvas)
        font = _font(14)
        for i, (panel, label) in enumerate(zip(panels, labels)):
            x = i * (S + margin)
            draw.text((x + 4, 3), label, fill=(30, 30, 30), font=font)
            canvas.paste(panel, (x, caption_h))
        return canvas

    def _render_original(self, S: int) -> Image.Image:
        panel = Image.new("RGB", (S, S), (255, 255, 255))
        img = self.original.copy()
        img.thumbnail((S, S), Image.Resampling.LANCZOS)
        panel.paste(img, ((S - img.width) // 2, (S - img.height) // 2))
        return panel

    def _render_gt(self, S: int) -> Image.Image:
        panel = Image.new("RGB", (S, S), (255, 255, 255))
        img = self.gt_image.convert("RGB")
        img.thumbnail((S, S), Image.Resampling.LANCZOS)
        panel.paste(img, ((S - img.width) // 2, (S - img.height) // 2))
        return panel

    def _render_reconstruction(self, S: int) -> Image.Image:
        bg = (0, 0, 0) if self.dark_bg else (255, 255, 255)
        ink = (235, 235, 235) if self.dark_bg else (50, 50, 50)
        panel = Image.new("RGB", (S, S), bg)
        draw = ImageDraw.Draw(panel)
        font = _font(13)
        for i, s in enumerate(self.strokes):
            self._draw_stroke(draw, s, S, color=ink, order=i + 1, font=font)
        if self.current is not None and self.current.points:
            self._draw_stroke(draw, self.current, S, color=(230, 40, 40), order=len(self.strokes) + 1, font=font)
        return panel

    def _draw_stroke(self, draw, stroke, S, color, order, font) -> None:
        pts = stroke.points
        if not pts:
            return
        pad = S * 0.04
        xs = [pad + p["x"] * (S - 2 * pad) for p in pts]
        ys = [pad + p["y"] * (S - 2 * pad) for p in pts]
        zs = [p["z"] for p in pts]

        if len(pts) == 1:
            r = max(2, int(3 + zs[0] * 5))
            draw.ellipse([xs[0] - r, ys[0] - r, xs[0] + r, ys[0] + r], fill=color)
        else:
            dx = catmull_rom(xs, samples=12)
            dy = catmull_rom(ys, samples=12)
            dz = catmull_rom(zs, samples=12)
            for i in range(len(dx) - 1):
                w = max(2, int(2 + dz[i] * 6))
                draw.line([(dx[i], dy[i]), (dx[i + 1], dy[i + 1])], fill=color, width=w, joint="curve")

        # 起笔绿圈 / 收笔红点
        draw.ellipse([xs[0] - 5, ys[0] - 5, xs[0] + 5, ys[0] + 5], outline=(0, 170, 0), width=2)
        draw.ellipse([xs[-1] - 4, ys[-1] - 4, xs[-1] + 4, ys[-1] + 4], fill=(220, 0, 0))
        # 笔顺编号
        draw.text((xs[0] + 8, ys[0] - 14), str(order), fill=(200, 0, 0), font=font)
