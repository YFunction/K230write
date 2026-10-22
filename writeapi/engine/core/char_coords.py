"""单个字 JSON → 实际坐标（适配弧形工作空间的机械臂）。

工作空间（机械臂可达区域）：
- 以原点为圆心
- 内半径 230 mm，外半径 380 mm
- x 轴上半部分的半环形（y ≥ 0）

坐标变换（对每个关键点）：
1. 归一化 (x, y) ∈ [0,1] → 以「字左下角」为基准的局部坐标：
   - lx = x * size          （左→右）
   - ly = (1 - y) * size    （下→上，把图的 y 翻转成向上）
2. 绕左下角基准点（局部原点）旋转 rotation_deg（逆时针为正）
3. 平移到 anchor (x, y)
4. z：抬笔 = +safe_height，落笔 = -feed_depth（正 Z 抬笔、负 Z 下压）

用法：
    from core.char_coords import char_to_actual, strokes_to_gcode
    strokes = char_to_actual(char, size=100)   # 默认对称居中 x=0，底部贴内半径 230
    gcode  = strokes_to_gcode(strokes, safe_height=10)
"""

from __future__ import annotations

import math
from typing import Any, List, Optional, Tuple

# 工作空间常量（半环形）
INNER_RADIUS = 230.0
OUTER_RADIUS = 380.0


# ---------------------------------------------------------------------------
# 坐标变换
# ---------------------------------------------------------------------------
def transform_point(
    x_norm: float,
    y_norm: float,
    anchor: Tuple[float, float],
    size: float,
    rotation_deg: float = 0.0,
) -> Tuple[float, float]:
    """归一化点 → 实际 (x, y) mm。

    左下角基准点 anchor 是局部原点；先算局部坐标（y 向上），
    再绕该点旋转、最后平移。
    """
    lx = float(x_norm) * size
    ly = (1.0 - float(y_norm)) * size  # 翻转 y：图 top→local top
    rad = math.radians(rotation_deg)
    rx = lx * math.cos(rad) - ly * math.sin(rad)
    ry = lx * math.sin(rad) + ly * math.cos(rad)
    return (anchor[0] + rx, anchor[1] + ry)


def char_to_actual(
    char: dict,
    anchor: Optional[Tuple[float, float]] = None,
    size: float = 100.0,
    rotation_deg: float = 0.0,
    feed_depth: float = 1.0,
    safe_height: float = 10.0,
    pressure_scale: float = 0.0,
) -> List[dict]:
    """单个字 JSON → 每个笔画的真实坐标点列。

    参数
    ----
    anchor         : 字左下角基准点位置 (x, y) mm。
                     默认 None = 自动对称居中：x = -size/2（居中于 x=0），y = 内半径 230。
    size           : 字边长 mm
    rotation_deg   : 旋转角度（度，绕左下角基准点，逆时针为正）
    feed_depth     : 给进深度 mm（落笔向下的深度）
    safe_height    : 安全高度 mm（抬笔高度，默认 10）
    pressure_scale : 压力 z → 额外下压量 mm/单位z（默认 0 = 恒定深度）

    返回
    ----
    [{"stroke_type", "order", "points": [(x, y, z, v), ...]}, ...]
    x/y 为实际 mm 坐标；z 为落笔深度（负值 = 下压）；v 保留速度 0-1。
    """
    if anchor is None:
        anchor = (-float(size) / 2.0, INNER_RADIUS)
    strokes = char.get("strokes", []) if isinstance(char, dict) else char
    out: List[dict] = []
    for si, s in enumerate(strokes):
        pts = s.get("points", []) if isinstance(s, dict) else []
        actual: List[Tuple[float, float, float, float]] = []
        for pt in pts:
            x, y = transform_point(float(pt["x"]), float(pt["y"]), anchor, size, rotation_deg)
            z = -float(feed_depth) - float(pt.get("z", 0.0)) * pressure_scale
            v = float(pt.get("v", 0.5))
            actual.append((round(x, 3), round(y, 3), round(z, 3), round(v, 2)))
        out.append({
            "stroke_type": str(s.get("stroke_type", "")) if isinstance(s, dict) else "",
            "order": int(s.get("order", si + 1)) if isinstance(s, dict) else si + 1,
            "points": actual,
        })
    return out


# ---------------------------------------------------------------------------
# 工作空间校验
# ---------------------------------------------------------------------------
def check_workspace(x: float, y: float) -> bool:
    """判断点是否在工作空间内（内半径 ≤ r ≤ 外半径 且 y ≥ 0）。"""
    r = math.hypot(float(x), float(y))
    return (INNER_RADIUS <= r <= OUTER_RADIUS) and (float(y) >= 0)


def workspace_report(strokes: List[dict]) -> Tuple[int, int]:
    """统计所有点中「在/不在」工作空间的数量，返回 (inside, outside)。"""
    inside = outside = 0
    for s in strokes:
        for (x, y, z, v) in s["points"]:
            if check_workspace(x, y):
                inside += 1
            else:
                outside += 1
    return inside, outside


# ---------------------------------------------------------------------------
# 插值：C2 三次贝塞尔样条 + 均匀弧长重采样
# 1) 自然三次样条 → 每段转为三次贝塞尔控制点（C2 连续，穿过所有关键点）
# 2) 沿整条笔画按弦长均匀重采样到 step_mm，使 G1 折线等距、足够密，
#    消除"一段一段"的可见折面与速度突变。
# ---------------------------------------------------------------------------
def _natural_spline_second_derivs(h: List[float], y: List[float]) -> List[float]:
    """解自然三次样条的二阶导 M（自然边界 M[0]=M[-1]=0），返回长度 n 的列表。"""
    n = len(y)
    M = [0.0] * n
    m = n - 2
    if m <= 0:
        return M
    sub = [0.0] * m
    diag = [0.0] * m
    sup = [0.0] * m
    rhs = [0.0] * m
    for j in range(m):
        i = j + 1  # 对应未知量 M[i]，i ∈ [1, n-2]
        diag[j] = 2.0 * (h[i - 1] + h[i])
        if j > 0:
            sub[j] = h[i - 1]
        if j < m - 1:
            sup[j] = h[i]
        rhs[j] = 6.0 * ((y[i + 1] - y[i]) / h[i] - (y[i] - y[i - 1]) / h[i - 1])
    # Thomas 前向消元
    for j in range(1, m):
        w = sub[j] / diag[j - 1]
        diag[j] -= w * sup[j - 1]
        rhs[j] -= w * rhs[j - 1]
    # 回代
    u = [0.0] * m
    u[m - 1] = rhs[m - 1] / diag[m - 1]
    for j in range(m - 2, -1, -1):
        u[j] = (rhs[j] - sup[j] * u[j + 1]) / diag[j]
    for j in range(m):
        M[j + 1] = u[j]
    return M


def _cubic_bezier_control_points(t: List[float], y: List[float]) -> List[Tuple[float, float, float, float]]:
    """返回每段三次贝塞尔控制点 [(Q0,Q1,Q2,Q3), ...]，C2 连续（自然三次样条）。

    推导：在局部参数 u∈[0,1]（t = t_i + u·h_i）下，该段三次多项式
        S(u) = Q0 + b·u + c·u² + d·u³
    其贝塞尔控制点为
        Q0 = y_i
        Q1 = Q0 + b/3
        Q2 = Q0 + 2b/3 + c/3
        Q3 = Q0 + b + c + d = y_{i+1}
    其中（注意 h_i² 因子，这是局部 u 参数化下正确形式）
        b = (y_{i+1} - y_i) - h_i²(2M_i + M_{i+1})/6
        c = M_i·h_i²/2
        d = (M_{i+1} - M_i)·h_i²/6
    """
    n = len(y)
    if n < 2:
        return []
    h = [max(t[i + 1] - t[i], 1e-9) for i in range(n - 1)]
    if n == 2:
        # 线性段：控制点取两端点三等分
        return [(y[0], y[0] + (y[1] - y[0]) / 3.0, y[0] + 2.0 * (y[1] - y[0]) / 3.0, y[1])]
    M = _natural_spline_second_derivs(h, y)
    segs: List[Tuple[float, float, float, float]] = []
    for i in range(n - 1):
        hi = h[i]
        Mi, Mip1 = M[i], M[i + 1]
        Q0 = y[i]
        Q3 = y[i + 1]
        b = (y[i + 1] - y[i]) - hi * hi * (2.0 * Mi + Mip1) / 6.0
        c = Mi * hi * hi / 2.0
        d = (Mip1 - Mi) * hi * hi / 6.0
        Q1 = Q0 + b / 3.0
        Q2 = Q0 + 2.0 * b / 3.0 + c / 3.0
        segs.append((Q0, Q1, Q2, Q3))
    return segs


def _bezier_point(q: Tuple[float, float, float, float], u: float) -> float:
    """计算三次贝塞尔 (Q0,Q1,Q2,Q3) 在参数 u 处的值。"""
    q0, q1, q2, q3 = q
    w0 = (1.0 - u) ** 3
    w1 = 3.0 * (1.0 - u) ** 2 * u
    w2 = 3.0 * (1.0 - u) * u ** 2
    w3 = u ** 3
    return w0 * q0 + w1 * q1 + w2 * q2 + w3 * q3


def _dense_sample_stroke(
    points: List[Tuple[float, float, float, float]],
    per_seg: int = 32,
) -> List[Tuple[float, float, float, float]]:
    """沿整条笔画做 C2 三次贝塞尔密集采样（每段 per_seg 个点）。"""
    n = len(points)
    if n <= 1:
        return points
    if n == 2:
        a, b = points[0], points[1]
        return [tuple(a[c] + (b[c] - a[c]) * (k / per_seg) for c in range(4)) for k in range(per_seg + 1)]
    t = [0.0]
    for i in range(1, n):
        t.append(t[-1] + math.hypot(points[i][0] - points[i - 1][0], points[i][1] - points[i - 1][1]))
    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    zs = [p[2] for p in points]
    vs = [p[3] for p in points]
    segs_x = _cubic_bezier_control_points(t, xs)
    segs_y = _cubic_bezier_control_points(t, ys)
    segs_z = _cubic_bezier_control_points(t, zs)
    segs_v = _cubic_bezier_control_points(t, vs)
    out: List[Tuple[float, float, float, float]] = []
    for i in range(len(segs_x)):
        for k in range(per_seg):
            u = k / per_seg
            out.append((
                _bezier_point(segs_x[i], u),
                _bezier_point(segs_y[i], u),
                _bezier_point(segs_z[i], u),
                _bezier_point(segs_v[i], u),
            ))
    out.append((xs[-1], ys[-1], zs[-1], vs[-1]))
    return out


def _resample_uniform(
    points: List[Tuple[float, float, float, float]],
    step_mm: float,
) -> List[Tuple[float, float, float, float]]:
    """把点列按累计弦长均匀重采样到 step_mm 间距（保留首尾点）。"""
    n = len(points)
    if n <= 1 or step_mm <= 0:
        return points
    arc = [0.0]
    for i in range(1, n):
        arc.append(arc[-1] + math.hypot(points[i][0] - points[i - 1][0], points[i][1] - points[i - 1][1]))
    total = arc[-1]
    if total <= 0:
        return points
    cnt = max(1, int(round(total / step_mm)))
    if cnt >= n - 1:
        return points  # 已足够密，无需再重采样
    out: List[Tuple[float, float, float, float]] = [points[0]]
    j = 1
    for k in range(1, cnt):
        target = total * k / cnt
        while j < n - 1 and arc[j] < target:
            j += 1
        seg0, seg1 = arc[j - 1], arc[j]
        alpha = 0.0 if seg1 == seg0 else (target - seg0) / (seg1 - seg0)
        p0, p1 = points[j - 1], points[j]
        out.append(tuple(p0[c] + (p1[c] - p0[c]) * alpha for c in range(4)))
    out.append(points[-1])
    return out


def _smooth_points(
    points: List[Tuple[float, float, float, float]],
    step_mm: float,
) -> List[Tuple[float, float, float, float]]:
    """C2 三次贝塞尔 + 均匀弧长重采样：把点列变成等距、足够密的平滑轨迹。

    step_mm：目标小段长度（mm），越小越平滑、GCode 越密；≤0 表示不插值。
    """
    n = len(points)
    if n <= 1 or step_mm <= 0:
        return points
    # 自适应密集采样密度：保证密集折线比 step_mm 更细（约 2 倍）。
    # 否则长段会因固定 per_seg 而达不到目标间距（这才是"一段一段"的根因之一）。
    longest = max(
        math.hypot(points[i][0] - points[i - 1][0], points[i][1] - points[i - 1][1])
        for i in range(1, n)
    )
    per_seg = max(8, min(512, int(math.ceil(longest / (step_mm / 2.0)))))
    dense = _dense_sample_stroke(points, per_seg=per_seg)
    uniform = _resample_uniform(dense, step_mm)
    return [
        (round(x, 3), round(y, 3), round(z, 3), round(max(0.0, min(1.0, v)), 2))
        for (x, y, z, v) in uniform
    ]


# ---------------------------------------------------------------------------
# GCode 输出
# ---------------------------------------------------------------------------
def strokes_to_gcode(
    strokes: List[dict],
    safe_height: float = 10.0,
    travel_feed: float = 3000.0,
    feed_min: float = 200.0,
    feed_max: float = 2000.0,
    step_mm: float = 0.5,
    return_home: bool = True,
) -> str:
    """把 char_to_actual 的输出转成 GCode（X/Y/Z 三轴，正 Z 抬笔、负 Z 下压）。

    step_mm：目标小段长度（mm）。轨迹先经 C2 三次贝塞尔插值，再按弧长均匀
    重采样到该间距，保证 G1 折线等距、足够密；≤0 表示不插值，直接用关键点折线。
    return_home=False 时只抬笔，不加入可能位于工作区外的原点移动。
    """
    lines: List[str] = [
        "; ===== 单字实际坐标 → GCode（半环形工作空间 230~380mm，C2 贝塞尔 + 均匀重采样）=====",
        "G21 ; mm",
        "G90 ; 绝对坐标",
        f"G0 Z{safe_height:.3f} ; 抬笔",
    ]
    if return_home:
        lines.append("G0 X0 Y0")
    for s in strokes:
        pts = s["points"]
        if not pts:
            continue
        pts = _smooth_points(pts, step_mm)  # C2 贝塞尔 + 均匀弧长重采样
        lines.append(f"; 第 {s['order']} 笔：{s['stroke_type']}（{len(pts)} 点）")
        x0, y0, z0, v0 = pts[0]
        lines.append(f"G0 Z{safe_height:.3f}")
        lines.append(f"G0 X{x0:.3f} Y{y0:.3f} F{travel_feed:.0f}")
        f0 = feed_min + max(0.0, min(1.0, v0)) * (feed_max - feed_min)
        lines.append(f"G1 Z{z0:.3f} F{f0:.0f}")
        for (x, y, z, v) in pts[1:]:
            f = feed_min + max(0.0, min(1.0, v)) * (feed_max - feed_min)
            lines.append(f"G1 X{x:.3f} Y{y:.3f} Z{z:.3f} F{f:.0f}")
    lines.append(f"G0 Z{safe_height:.3f} ; 抬笔")
    if return_home:
        lines.append("G0 X0 Y0")
    lines.append("M2 ; 结束")
    return "\n".join(lines) + "\n"
