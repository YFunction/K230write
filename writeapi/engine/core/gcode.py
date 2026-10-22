"""把笔迹提取结果转换为 GCode（笔式绘图仪 / GRBL CNC）。

映射规则：
- 归一化坐标 (x, y) → 物理坐标 (mm)：x→X 轴，y→Y 轴（默认翻转，使字正向）
- 压力 z → 落笔深度（Z 轴下压量：z 越大压得越深、墨色越浓）
- 速度 v → 进给速度 F（mm/min：v 越大进给越快）
- 笔画 order → 书写顺序，逐笔「抬笔 → 空程移笔 → 落笔 → 行笔」
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, List

from core.visualizer import catmull_rom


@dataclass
class GCodeParams:
    """GCode 转换参数。"""

    width: float = 120.0          # 绘图区宽 (mm)
    height: float = 120.0         # 绘图区高 (mm)
    pen_up_z: float = 5.0         # 抬笔 Z (mm)
    pen_down_z: float = 0.0       # 落笔基准 Z (mm)
    pressure_scale: float = 1.0   # 压力→下压量 (mm / 单位 z)；0 表示忽略压力、恒为落笔基准
    feed_min: float = 200.0       # 最小进给 (mm/min)，对应 v=0
    feed_max: float = 2000.0      # 最大进给 (mm/min)，对应 v=1
    travel_feed: float = 3000.0   # 空程移动进给 (mm/min)
    flip_y: bool = True           # 是否翻转 Y（AxiDraw 风格：图 y 向下 → 机器 Y 向上）
    smooth: int = 4               # Catmull-Rom 每段插值点数（0=不插值）


def _fmt(v: float) -> str:
    return f"{v:.3f}"


def _smooth(pts: List[dict], samples: int) -> List[dict]:
    """对笔画关键点做样条加密，使 G1 轨迹更平滑。"""
    if samples <= 0 or len(pts) <= 2:
        return pts
    xs = [p["x"] for p in pts]
    ys = [p["y"] for p in pts]
    zs = [p["z"] for p in pts]
    vs = [p["v"] for p in pts]
    dx = catmull_rom(xs, samples)
    dy = catmull_rom(ys, samples)
    dz = catmull_rom(zs, samples)
    dv = catmull_rom(vs, samples)
    return [{"x": dx[i], "y": dy[i], "z": dz[i], "v": dv[i]} for i in range(len(dx))]


def _y(pt_y: float, p: GCodeParams) -> float:
    return (1 - pt_y if p.flip_y else pt_y) * p.height


def _z(pt_z: float, p: GCodeParams) -> float:
    if p.pressure_scale:
        return p.pen_down_z - float(pt_z) * p.pressure_scale
    return p.pen_down_z


def _f(pt_v: float, p: GCodeParams) -> float:
    v = max(0.0, min(1.0, float(pt_v)))
    return p.feed_min + v * (p.feed_max - p.feed_min)


def result_to_gcode(data: dict, params: GCodeParams | None = None) -> str:
    """把笔迹提取结果转换为 GCode 文本。"""
    p = params or GCodeParams()
    lines: List[str] = [
        "; ===== 书法笔迹 → GCode =====",
        "; 坐标 X/Y = mm，Z = 落笔深度（压力 z），F = 进给速度（速度 v）",
        "G21 ; 单位：毫米",
        "G90 ; 绝对坐标",
        f"G0 Z{p.pen_up_z:.2f} ; 抬笔",
        "G0 X0 Y0",
    ]

    total = 0
    for char in data.get("characters", []):
        name = str(char.get("character", "") if isinstance(char, dict) else "")
        strokes = char.get("strokes", []) if isinstance(char, dict) else []
        lines.append(f"; --- 字：{name or '?'}（{len(strokes)} 笔）---")
        for stroke in strokes:
            pts = stroke.get("points", []) if isinstance(stroke, dict) else []
            if not pts:
                continue
            pts = _smooth(pts, p.smooth)
            stype = str(stroke.get("stroke_type", "") if isinstance(stroke, dict) else "")
            order = stroke.get("order", total + 1) if isinstance(stroke, dict) else total + 1
            total += 1

            x0 = float(pts[0]["x"]) * p.width
            y0 = _y(pts[0]["y"], p)
            lines.append(f"; 第 {order} 笔：{stype}（{len(pts)} 点）")
            # 抬笔 → 空程移到起笔
            lines.append(f"G0 Z{p.pen_up_z:.2f}")
            lines.append(f"G0 X{_fmt(x0)} Y{_fmt(y0)} F{p.travel_feed:.0f}")
            # 落笔（首点压力决定深度）
            lines.append(f"G1 Z{_fmt(_z(pts[0]['z'], p))} F{_fmt(_f(pts[0]['v'], p))}")
            # 行笔
            for pt in pts[1:]:
                x = float(pt["x"]) * p.width
                y = _y(pt["y"], p)
                lines.append(
                    f"G1 X{_fmt(x)} Y{_fmt(y)} Z{_fmt(_z(pt['z'], p))} F{_fmt(_f(pt['v'], p))}"
                )

    lines.append(f"G0 Z{p.pen_up_z:.2f} ; 抬笔")
    lines.append("G0 X0 Y0")
    lines.append("M2 ; 程序结束")
    return "\n".join(lines) + "\n"
