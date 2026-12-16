#!/usr/bin/env python3
"""HEXBOT task menu with on-demand Gwrite generation and Z/E manual control.

The six writing presets are virtual tasks: on selection, Gwrite renders and
validates a temporary G-code stream which is sent to the configured DexArm UART.
No generated task file is retained. K12 opens axis control; K5/K16 stop an
active move and request M410 after motion has started.
"""

import hashlib
import json
import math
import os
import queue
import re
import select
import signal
import subprocess
import sys
import threading
import time
import traceback
from dataclasses import dataclass
from pathlib import Path

from oled_text import OLEDText

sys.path.insert(0, "/opt/hexbot-web/control_web")
from shared_control import claim_keypad, snapshot

TASK_DIR = Path("/root/hexbot_tasks")
PRECOMPUTED_DIR = TASK_DIR / "precomputed"
GENERATED_TASK_INDEX = Path("/root/.config/gwrite/generated_tasks.json")
GENERATED_TASK_NAME = re.compile(r"^GWRITE_[0-9a-f]{12}\.gcode$")
GWRITE_SCRIPT = "/opt/gwrite/bin/gwrite.py"
SCANNER = "/root/hexbot_matrix_keypad"
ARM_PORT = os.environ.get("HEXBOT_ARM_PORT", "/dev/ttyS3")
ARM_BAUD = int(os.environ.get("HEXBOT_ARM_BAUD", "1000000"))
if ARM_PORT not in ("/dev/ttyS2", "/dev/ttyS3") or ARM_BAUD <= 0:
    raise ValueError("无效的机械臂串口设置")
BASE_SERVICE = "hexbot-oled.service"
KEY_EVENT = re.compile(r"^C[1-4] U[1-4] K(\d{1,2})\? (DOWN|UP)$")
MOTION = re.compile(r"^G(?:0|1)$")
NUMBER = r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)"
WORD = re.compile(rf"^([XYZEF])({NUMBER})$")
READ_ONLY = {"M114", "M115", "M2010", "M2011"}
SIM_ONLY = {"G0", "G1", "G21", "G90"}
MAX_BYTES = 1_000_000
MAX_COMMANDS = 20_000
ZERO_PROFILE = Path("/root/.config/dexarm/work_height.json")
# E is the live conveyor-axis coordinate; E+ was physically confirmed to move
# the rail toward world X+. Rebase each paper-zero task from fresh M114 E.
# Accept the route generator's full bounded range. The GCode loader independently
# caps a task span at 1000 mm; do not mistake an old temporary E origin for a
# physical rail endpoint. Runtime E coordinates are rebased from fresh M114.
RAIL_MAX_POSITIVE_TRAVEL_MM = 1000.0
# The firmware's default M92 E379.20 is not the measured rail scale. A prior
# 10 mm probe confirmed M92 E170.4 produces approximately 10 mm of X+ travel.
RAIL_E_STEPS = 170.4
STAGING_FEEDRATE = 600.0
STAGING_TRAVEL_CLEARANCE_MM = 20.0
CAL_STEPS = (0.1, 0.5, 1.0, 5.0, 10.0, 20.0)
CAL_FEEDRATE = 6000.0  # mm/min; Z jog, previously F3000
RAIL_JOG_FEEDRATE = 1200.0  # mm/min; E jog, previously F300
RAIL_JOG_SEGMENT_MM = 10.0
PIPELINE_PRESETS = (
    ("LIVE_01_SPRING", "春暖花开"),
    ("LIVE_02_MOUNTAIN", "山清水秀"),
    ("LIVE_03_SUNNY", "风和日丽"),
    ("LIVE_04_VIRTUE", "厚德载物"),
    ("LIVE_05_TRANQUIL", "宁静致远"),
    ("LIVE_06_NEWYEAR", "新年对联"),
)
READONLY_PRESETS = (
    ("01_POSITION", "机械臂位置", "M114"),
    ("02_FIRMWARE", "固件信息", "M115"),
)
DEFAULT_MOVE_FEEDRATE = 3000.0
REAL_WRITE_LIMITS = {"X": (-95.0, 95.0), "Y": (240.0, 360.0),
                     "Z": (-1.1, 10.1), "F": (500.0, 3000.0)}
REAL_SAFE_RADIUS = (245.0, 365.0)
CAL_HINTS = ("K11 Z+ K7 Z-", "K10 E+ K6 E-", "K14步长 K9查位",
             "长K13设Z零", "E+向X+ E-向X-")
LIST_HINTS = ("K2/3翻页 K1详情", "K12轴控 K15查IP")
TASK_TITLES = {
    "01_POSITION": "机械臂位置",
    "02_FIRMWARE": "固件信息",
    "03_CALLIGRAPHY": "书写样例",
    "04_SPRING": "春暖花开",
    "05_MOUNTAIN": "山清水秀",
    "06_SUNNY": "风和日丽",
    "07_VIRTUE": "厚德载物",
    "08_TRANQUIL": "宁静致远",
    "09_NEWYEAR": "新年对联",
}


@dataclass(frozen=True)
class Task:
    name: str
    commands: tuple[str, ...]
    mode: str
    digest: str
    error: str = ""
    title: str = ""
    pipeline_text: str = ""
    source_path: Path | None = None
    plan: dict | None = None


class TaskStartError(Exception):
    """A specific preflight condition prevented a writing task from starting."""


def generated_task_titles() -> dict[str, str]:
    try:
        raw = json.loads(GENERATED_TASK_INDEX.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return {}
    if not isinstance(raw, dict):
        return {}
    return {
        name: title for name, title in raw.items()
        if isinstance(name, str) and GENERATED_TASK_NAME.fullmatch(name)
        and isinstance(title, str) and title.strip()
    }


def parse_task(path: Path, generated_titles=None, payload_override=None,
               live_pipeline=False) -> Task:
    try:
        if payload_override is None:
            if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_BYTES:
                raise ValueError("BAD FILE/SIZE")
            payload = path.read_bytes()
        else:
            payload = payload_override
            if len(payload) > MAX_BYTES:
                raise ValueError("BAD FILE/SIZE")
        generated_titles = generated_titles or {}
        is_real_write = live_pipeline
        digest = hashlib.sha256(payload).hexdigest()[:12]
        lines = payload.decode("utf-8-sig").splitlines()
        commands = []
        position_xy = {"X": None, "Y": None}
        previous_xy = None
        for line in lines:
            code = line.split(";", 1)[0].strip().upper()
            if not code:
                continue
            if not code.isascii() or len(code.encode("ascii")) > 90:
                raise ValueError("BAD CMD LENGTH")
            opcode, *words = code.split()
            if opcode not in READ_ONLY | SIM_ONLY:
                raise ValueError("CMD NOT ALLOWED")
            if is_real_write and opcode not in {"G0", "G1", "G21", "G90"}:
                raise ValueError("WRITE CMD NOT ALLOWED")
            if opcode in READ_ONLY | {"G21", "G90"} and words:
                raise ValueError("BAD CMD WORDS")
            if MOTION.fullmatch(opcode):
                if not words or not all(WORD.fullmatch(word) for word in words):
                    raise ValueError("BAD MOVE")
                axes = [WORD.fullmatch(word).group(1) for word in words]
                if len(axes) != len(set(axes)):
                    raise ValueError("DUPLICATE AXIS")
                move_values = {}
                for word in words:
                    match = WORD.fullmatch(word)
                    value = float(match.group(2))
                    if not math.isfinite(value) or (match.group(1) == "F" and value <= 0):
                        raise ValueError("BAD NUMBER")
                    if is_real_write:
                        axis = match.group(1)
                        if axis not in REAL_WRITE_LIMITS:
                            raise ValueError("WRITE AXIS NOT ALLOWED")
                        low, high = REAL_WRITE_LIMITS[axis]
                        if not low <= value <= high:
                            raise ValueError("WRITE OUT OF RANGE")
                        if axis in ("X", "Y"):
                            move_values[axis] = value
                if is_real_write:
                    position_xy.update(move_values)
                    if all(position_xy[axis] is not None for axis in ("X", "Y")):
                        current_xy = (position_xy["X"], position_xy["Y"])
                        radius = math.hypot(*current_xy)
                        if (current_xy[1] < 0 or not REAL_SAFE_RADIUS[0] <= radius
                                <= REAL_SAFE_RADIUS[1]):
                            raise ValueError("WRITE OUTSIDE SAFE ARC")
                        if previous_xy is not None:
                            distance = math.hypot(current_xy[0] - previous_xy[0],
                                                  current_xy[1] - previous_xy[1])
                            segments = max(1, math.ceil(distance / 2.0))
                            for segment in range(1, segments):
                                t = segment / segments
                                px = previous_xy[0] + (current_xy[0] - previous_xy[0]) * t
                                py = previous_xy[1] + (current_xy[1] - previous_xy[1]) * t
                                segment_radius = math.hypot(px, py)
                                if not REAL_SAFE_RADIUS[0] <= segment_radius <= REAL_SAFE_RADIUS[1]:
                                    raise ValueError("MOVE CROSSES SAFE ARC")
                        previous_xy = current_xy
                if is_real_write and "F" not in axes:
                    words.append("F%g" % DEFAULT_MOVE_FEEDRATE)
                    code = " ".join((opcode, *words))
            commands.append(code)
            if len(commands) > MAX_COMMANDS:
                raise ValueError("TOO MANY LINES")
        if not commands:
            raise ValueError("EMPTY FILE")
        mode = "REAL READONLY" if all(c in READ_ONLY for c in commands) else "SIM MOTION"
        if mode == "SIM MOTION":
            opcodes = [c.split()[0] for c in commands]
            if any(c in READ_ONLY for c in opcodes):
                raise ValueError("MIXED COMMANDS")
            if opcodes[:2] != ["G21", "G90"]:
                raise ValueError("NEED G21 G90")
            if is_real_write:
                mode = "REAL MOTION"
        return Task(path.stem, tuple(commands), mode, digest,
                    title=generated_titles.get(path.name, ""),
                    source_path=path)
    except (OSError, UnicodeError, ValueError) as exc:
        return Task(path.stem, (), "INVALID", "", str(exc)[:80],
                    source_path=path)


TRADITIONAL_DISPLAY = str.maketrans({
    "歲": "岁", "壽": "寿", "滿": "满", "門": "门", "書": "书",
    "習": "习", "張": "张", "長": "长", "學": "学", "韓": "韩",
})
FU_SOURCE_TITLES = (
    ("ma_shan_zheng", "福-麻山正"),
    ("zhi_mang_xing", "福-智芒星"),
    ("liu_jian_mao_cao", "福-刘剑毛草"),
    ("long_cang", "福-龙藏"),
    ("lxgw_wenkai", "福-LXGW文楷"),
)


def precomputed_title(plan: dict) -> str:
    task_id = str(plan.get("task_id", ""))
    if plan.get("kind") == "fu":
        for suffix, title in FU_SOURCE_TITLES:
            if task_id.endswith(suffix):
                return title
    text = str(plan.get("text", "")).translate(TRADITIONAL_DISPLAY)
    role = {"upper": "上联", "lower": "下联"}.get(plan.get("role"))
    return text + ("-" + role if role else "")


def parse_precomputed_task(path: Path) -> Task:
    """Load a paper-zero G-code with its hashed plan and check the full path."""
    plan = None
    title = path.parent.name
    task_id = path.parent.name
    try:
        plan_path = path.with_name("task.plan.json")
        if (path.is_symlink() or path.parent.is_symlink() or plan_path.is_symlink()
                or not path.is_file() or not plan_path.is_file()
                or path.stat().st_size > MAX_BYTES):
            raise ValueError("GCODE/PLAN MISSING OR TOO LARGE")
        payload = path.read_bytes()
        plan = json.loads(plan_path.read_text(encoding="utf-8"))
        if not isinstance(plan, dict) or plan.get("schema") != 1:
            raise ValueError("UNSUPPORTED PLAN")
        task_id = plan.get("task_id")
        title = precomputed_title(plan)
        if not isinstance(task_id, str) or task_id != path.parent.name:
            raise ValueError("TASK ID MISMATCH")
        if plan.get("coordinate_system") != "paper_zero":
            raise ValueError("UNKNOWN COORDINATES")
        if plan.get("gcode_file") != "task.gcode":
            raise ValueError("GCODE NAME MISMATCH")
        if not plan.get("return_to_origin"):
            raise ValueError("TASK MUST RETURN TO ORIGIN")
        if hashlib.sha256(payload).hexdigest() != plan.get("gcode_sha256"):
            raise ValueError("GCODE HASH MISMATCH")

        initial = tuple(float(value) for value in plan["initial_work_xyze"])
        if len(initial) != 4:
            raise ValueError("BAD TASK START")
        travel = float(plan["rail_required_travel_mm"])
        work_e_origin = float(plan.get("rail_origin_work_mm", 0.0))
        paper_z = float(plan.get("paper_z", 0.0))
        workspace = plan.get("workspace")
        if (not math.isfinite(travel) or travel < 0 or travel > 1000
                or not math.isfinite(work_e_origin) or not math.isfinite(paper_z)):
            raise ValueError("BAD PLAN LIMITS")

        sys.path.insert(0, "/opt/dexarm")
        from dexarm.gcode_loader import Settings as GCodeSettings, compile_gcode

        logical_e_min = min(work_e_origin, initial[3])
        logical_e_max = max(work_e_origin + travel, initial[3])
        if logical_e_max - logical_e_min < 1.0:
            logical_e_max = logical_e_min + 1.0
        settings = GCodeSettings(
            paper_z=paper_z, initial=initial, e_min=logical_e_min,
            e_max=logical_e_max, e_steps=RAIL_E_STEPS, workspace=workspace,
        )
        commands, summary = compile_gcode(payload.decode("utf-8-sig"), settings)
        if math.dist(summary["final_xyze"], initial) > 0.001:
            raise ValueError("TASK DOES NOT RETURN TO START")

        e_low = summary["bounds"]["E"][0] - work_e_origin
        e_high = summary["bounds"]["E"][1] - work_e_origin
        if (e_low < -0.001
                or e_high > RAIL_MAX_POSITIVE_TRAVEL_MM + 0.001):
            return Task(task_id, tuple(command.code for command in commands),
                        "BLOCKED", hashlib.sha256(payload).hexdigest()[:12],
                        "X+方向需%gmm，当前单次限值%gmm" % (
                            max(0.0, e_high), RAIL_MAX_POSITIVE_TRAVEL_MM), title,
                        source_path=path, plan=plan)
        return Task(task_id, tuple(command.code for command in commands),
                    "REAL MOTION", hashlib.sha256(payload).hexdigest()[:12],
                    title=title, source_path=path, plan=plan)
    except (KeyError, OSError, UnicodeError, TypeError, ValueError,
            json.JSONDecodeError) as exc:
        return Task(task_id, (), "INVALID", "", str(exc)[:80], title,
                    source_path=path, plan=plan)


def task_inventory_signature():
    entries = []
    paths = list(TASK_DIR.glob("*.gcode"))
    if PRECOMPUTED_DIR.is_dir():
        paths.extend(PRECOMPUTED_DIR.rglob("task.gcode"))
        paths.extend(PRECOMPUTED_DIR.rglob("task.plan.json"))
    paths.append(GENERATED_TASK_INDEX)
    for path in sorted(paths, key=str):
        try:
            stat = path.stat()
            entries.append((str(path), stat.st_mtime_ns, stat.st_size))
        except OSError:
            entries.append((str(path), None, None))
    return tuple(entries)


def render_pipeline_task(task: Task) -> Task:
    if task.mode != "PIPELINE MOTION" or not task.pipeline_text:
        raise ValueError("not a Gwrite pipeline task")
    process = subprocess.run(
        ["/usr/bin/python3", GWRITE_SCRIPT, "--render", "--text", task.pipeline_text],
        cwd="/opt/gwrite", stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, encoding="utf-8", errors="replace", timeout=120,
    )
    if process.returncode:
        detail = process.stderr.strip() or "Gwrite rendering failed"
        raise RuntimeError(detail[-80:])
    try:
        payload = process.stdout.encode("ascii")
    except UnicodeEncodeError as exc:
        raise ValueError("renderer returned non-ASCII G-code") from exc
    filename = "GWRITE_%s.gcode" % hashlib.sha256(
        task.pipeline_text.encode("utf-8")).hexdigest()[:12]
    rendered = parse_task(
        Path(filename), {filename: task.pipeline_text},
        payload_override=payload, live_pipeline=True,
    )
    if rendered.mode != "REAL MOTION":
        raise ValueError(rendered.error or "rendered G-code failed safety checks")
    return rendered


def device_gcode(command: str, work_zero_device_z: float) -> str:
    """Translate a work-coordinate Z target into the DexArm device frame."""
    opcode, *words = command.split()
    if not MOTION.fullmatch(opcode):
        return command
    translated = [opcode]
    for word in words:
        match = WORD.fullmatch(word)
        if match and match.group(1) == "Z":
            device_z = float(match.group(2)) + work_zero_device_z
            translated.append("Z%.3f" % device_z)
        else:
            translated.append(word)
    return " ".join(translated)


def wait_for_stage_position(arm, expected, cancel: threading.Event,
                            description: str):
    """Wait for measured XYZE; an early M400 ACK is not proof of arrival."""
    from dexarm.gcode_loader import GCodeError, read_position

    deadline = time.monotonic() + 120.0
    while True:
        if cancel.is_set():
            raise RuntimeError("任务已取消")
        try:
            actual = read_position(arm)
        except GCodeError as exc:
            if (not str(exc).startswith("M114 连续五次未返回完整 XYZE")
                    or time.monotonic() >= deadline):
                raise
            time.sleep(0.2)
            continue
        if (math.dist(actual[:3], expected[:3]) <= 0.5
                and abs(actual[3] - expected[3]) <= 0.05):
            return actual
        if time.monotonic() >= deadline:
            raise TaskStartError(f"{description}未到位：目标{expected} 实际{actual}")
        time.sleep(0.2)


def stage_from_current_position(arm, cancel: threading.Event,
                                messages: queue.Queue, position,
                                paper_z: float, target_xy, target_z: float,
                                workspace_limits):
    """Normalize Z above the paper before any lateral move to a task start."""
    xmin, xmax, ymin, ymax, rmin, rmax = workspace_limits
    x, y, z, e = (float(value) for value in position)
    clearance = z - paper_z
    if not all(math.isfinite(value) for value in (x, y, z, e, paper_z, target_z)):
        raise TaskStartError("设备或纸面坐标无效；未移动机械臂")
    if clearance < -2.0:
        raise TaskStartError("当前Z低于纸面超过2mm；请核对Z零点")
    if not (xmin <= x <= xmax and ymin <= y <= ymax):
        raise TaskStartError("当前位置不在任务安全工作区；未移动机械臂")
    tx, ty = (float(value) for value in target_xy)
    if not all(math.isfinite(value) for value in (tx, ty)) or not (
            xmin <= tx <= xmax and ymin <= ty <= ymax):
        raise TaskStartError("任务起点不在安全工作区；未移动机械臂")
    dx, dy = tx - x, ty - y
    length_sq = dx * dx + dy * dy
    t = max(0.0, min(1.0, -(x * dx + y * dy) / length_sq)) if length_sq else 0.0
    closest_radius = math.hypot(x + t * dx, y + t * dy)
    farthest_radius = max(math.hypot(x, y), math.hypot(tx, ty))
    if closest_radius < rmin or farthest_radius > rmax:
        raise TaskStartError("空移路径越出安全工作区；未移动机械臂")
    if not paper_z - 2.0 <= target_z <= paper_z + 30.0:
        raise TaskStartError("任务起点高度不安全；未移动机械臂")
    travel_z = max(paper_z + STAGING_TRAVEL_CLEARANCE_MM, target_z)
    if cancel.is_set():
        raise RuntimeError("任务已取消")

    arm.set_units_mm()
    arm.set_absolute()
    motion_started = False
    if abs(travel_z - z) > 0.4:
        if cancel.is_set():
            raise RuntimeError("任务已取消")
        messages.put(("MOTION_STARTED", 0, ""))
        motion_started = True
        messages.put(("STEP", 0, "调整Z到安全空移高度"))
        arm.move_to(z=travel_z, feedrate=STAGING_FEEDRATE, timeout_s=15.0)
        arm.sync(timeout_s=120.0)
        moved = wait_for_stage_position(arm, (x, y, travel_z, e), cancel,
                                        "调整Z")
        z = moved[2]
    if math.hypot(dx, dy) > 0.4:
        if cancel.is_set():
            raise RuntimeError("任务已取消")
        messages.put(("MOTION_STARTED", 0, ""))
        motion_started = True
        messages.put(("STEP", 0, "安全高度移动到任务起点"))
        arm.move_to(x=tx, y=ty, feedrate=STAGING_FEEDRATE, timeout_s=15.0)
        arm.sync(timeout_s=120.0)
        wait_for_stage_position(arm, (tx, ty, z, e), cancel, "空移")
    if abs(target_z - z) > 0.4:
        if cancel.is_set():
            raise RuntimeError("任务已取消")
        if not motion_started:
            messages.put(("MOTION_STARTED", 0, ""))
        messages.put(("STEP", 0, "缓慢移动到任务起点高度"))
        arm.move_to(z=target_z, feedrate=STAGING_FEEDRATE, timeout_s=15.0)
        arm.sync(timeout_s=120.0)
    final = wait_for_stage_position(arm, (tx, ty, target_z, e), cancel,
                                    "任务起点")
    return final


def load_tasks() -> list[Task]:
    TASK_DIR.mkdir(parents=True, exist_ok=True)
    titles = generated_task_titles()
    readonly = [Task(name, (command,), "REAL READONLY", "", title=title)
                for name, title, command in READONLY_PRESETS]
    file_tasks = [parse_task(path, titles, live_pipeline=bool(titles.get(path.name)))
                  for path in sorted(TASK_DIR.glob("*.gcode"),
                                     key=lambda item: titles.get(item.name, item.name).lower())]
    if PRECOMPUTED_DIR.is_dir():
        imported = sorted(PRECOMPUTED_DIR.rglob("task.gcode"),
                          key=lambda item: item.parent.name.lower())
        file_tasks.extend(parse_precomputed_task(path) for path in imported)
    file_tasks.sort(key=lambda task: task.title.casefold() if task.title else task.name.casefold())

    presets = []
    selected_paths = set()
    for name, text in PIPELINE_PRESETS:
        match = next((task for task in file_tasks
                      if (task.plan and task.plan.get("text") == text)
                      or (task.title == text and task.name.startswith("GWRITE_"))), None)
        if match is not None:
            presets.append(match)
            if match.source_path is not None:
                selected_paths.add(str(match.source_path))
        else:
            presets.append(Task(name, (), "PIPELINE MOTION", "", title=text,
                                pipeline_text=text))
    extras = [task for task in file_tasks
              if task.source_path is None or str(task.source_path) not in selected_paths]
    return readonly + presets + extras


def run_precomputed_task(task: Task, cancel: threading.Event,
                         messages: queue.Queue):
    """Map a checked paper-zero file to the calibrated device frame and stream it."""
    if task.mode != "REAL MOTION" or task.plan is None or task.source_path is None:
        raise ValueError("precomputed G-code task is not runnable")
    sys.path.insert(0, "/opt/dexarm")
    from dexarm.arm import DexArm
    from dexarm.manual import ManualController
    from dexarm.gcode_loader import Settings as GCodeSettings, UserStopped, stream_file

    plan = task.plan
    initial = tuple(float(value) for value in plan["initial_work_xyze"])
    work_zero_device_z = None
    actual_xyze = None
    messages.put(("TOTAL", len(task.commands), ""))
    with DexArm(ARM_PORT, baudrate=ARM_BAUD) as arm:
        control = ManualController(arm, ZERO_PROFILE,
                                   feedrate=CAL_FEEDRATE,
                                   step_mm=CAL_STEPS[0])
        work_zero_device_z = control.load_zero()
        actual_xyze = control.position()
        device_paper_z = work_zero_device_z + float(plan.get("paper_z", 0.0))
        from dexarm.gcode_loader import WORKSPACE_WINDOWS
        limits = WORKSPACE_WINDOWS[plan["workspace"]]
        actual_xyze = stage_from_current_position(
            arm, cancel, messages, actual_xyze, device_paper_z,
            initial[:2], device_paper_z + initial[2], limits,
        )
    if cancel.is_set():
        messages.put(("STOPPED", 0, "cancelled before streaming"))
        return

    work_e_origin = float(plan.get("rail_origin_work_mm", 0.0))
    # The controller's M114 E is the conveyor position now. Anchor this task's
    # work-coordinate E0 to the live position instead of assuming a stale -270.
    device_e_origin = actual_xyze[3] - work_e_origin
    work_e_min = min(work_e_origin, initial[3])
    work_e_max = max(work_e_origin + float(plan.get("rail_required_travel_mm", 0.0)),
                     initial[3])
    if work_e_max - work_e_min < 1.0:
        work_e_max = work_e_min + 1.0
    settings = GCodeSettings(
        port=ARM_PORT, baudrate=ARM_BAUD, paper_z=device_paper_z,
        initial=(initial[0], initial[1], device_paper_z + initial[2],
                 device_e_origin + initial[3]),
        e_min=device_e_origin + work_e_min,
        e_max=device_e_origin + work_e_max, e_steps=RAIL_E_STEPS,
        workspace=plan["workspace"],
    )
    messages.put(("TOTAL", len(task.commands), ""))
    motion_reported = False

    def report_progress(info):
        nonlocal motion_reported
        if "error" in info:
            messages.put(("STEP", int(info.get("index", 0)), str(info["error"])[:32]))
            return
        if not motion_reported and info.get("index", 0):
            motion_reported = True
            messages.put(("MOTION_STARTED", 0, ""))
        messages.put(("STEP", int(info.get("index", 0)),
                      str(info.get("code", "GCode"))[:32]))

    try:
        report = stream_file(
            task.source_path, settings, stop_event=cancel,
            progress=report_progress,
            expected_sha256=plan["gcode_sha256"],
            work_origin=(device_paper_z, device_e_origin),
        )
    except UserStopped:
        messages.put(("STOPPED", 0, "M410 requested by GCode loader"))
        return
    messages.put(("DONE", report["summary"]["commands"], task.digest))


def draw(screen: OLEDText, *lines: str):
    visible = tuple(screen.fit_text(line) for line in lines[:screen.rows])
    if getattr(screen, "_hexbot_lines", None) == visible:
        return
    screen._hexbot_lines = visible
    screen.lines.clear()
    for line in visible:
        screen.push_line(line)
    screen.render()


def task_title(task: Task) -> str:
    return task.title or TASK_TITLES.get(task.name, task.name)


def scrolling_title(screen: OLEDText, text: str, elapsed: float) -> str:
    if sum(screen.char_width(char) for char in text) <= 128:
        return text
    cycle = text + "   "
    offset = int(elapsed / 0.35) % len(cycle)
    visible = []
    used = 0
    for char in (cycle + cycle)[offset:]:
        width = screen.char_width(char)
        if used + width > 128:
            break
        visible.append(char)
        used += width
    return "".join(visible)


def task_mode_label(task: Task) -> str:
    return {
        "PIPELINE MOTION": "按需生成",
        "REAL MOTION": "真实书写",
        "SIM MOTION": "仿真任务",
        "REAL READONLY": "只读查询",
        "INVALID": "文件错误",
        "BLOCKED": "行程需复标",
    }.get(task.mode, task.mode)


def task_summary(task: Task) -> str:
    if task.mode in ("BLOCKED", "INVALID"):
        return task.error or task_mode_label(task)
    if task.pipeline_text:
        return "按需生成轨迹"
    if task.plan:
        travel = float(task.plan.get("rail_required_travel_mm", 0.0))
        return "GCode %d行 滑轨%gmm" % (len(task.commands), travel)
    return f"{task_mode_label(task)} {len(task.commands)}行"


def run_task(task: Task, cancel: threading.Event, messages: queue.Queue):
    if task.mode not in ("REAL READONLY", "REAL MOTION", "PIPELINE MOTION"):
        _run_task(task, cancel, messages)
        return
    try:
        with claim_keypad():
            if cancel.is_set():
                messages.put(("STOPPED", 0, ""))
                return
            _run_task(task, cancel, messages)
    except Exception as exc:
        messages.put(("ERROR", 0, f"控制权获取失败：{exc}"[:160]))


def _run_task(task: Task, cancel: threading.Event, messages: queue.Queue):
    try:
        if task.plan is not None:
            run_precomputed_task(task, cancel, messages)
            return
        commands = task.commands
        digest = task.digest
        if task.mode == "PIPELINE MOTION":
            messages.put(("RENDER", 0, ""))
            if cancel.is_set():
                messages.put(("STOPPED", 0, "cancelled before rendering"))
                return
            rendered = render_pipeline_task(task)
            commands = rendered.commands
            digest = rendered.digest
            if cancel.is_set():
                messages.put(("STOPPED", 0, "cancelled before motion"))
                return
            messages.put(("TOTAL", len(commands), ""))

        if task.mode == "REAL READONLY":
            sys.path.insert(0, "/opt/dexarm")
            from dexarm.arm import DexArm
            with DexArm(ARM_PORT, baudrate=ARM_BAUD) as arm:
                for number, cmd in enumerate(commands, 1):
                    if cancel.is_set():
                        messages.put(("STOPPED", number - 1, ""))
                        return
                    messages.put(("STEP", number, cmd))
                    reply = arm.send(cmd, timeout_s=5.0)
                    first = next((s for s in reply.lines if s.strip() and s.strip() != "ok"), "OK")
                    messages.put(("REPLY", number, first[:32]))
        elif task.mode in ("REAL MOTION", "PIPELINE MOTION"):
            sys.path.insert(0, "/opt/dexarm")
            from dexarm.arm import DexArm
            from dexarm.manual import ManualController
            with DexArm(ARM_PORT, baudrate=ARM_BAUD) as arm:
                firmware = arm.get_marlin_info()
                if "FIRMWARE_NAME:" not in firmware:
                    raise RuntimeError("DexArm firmware not identified")
                control = ManualController(arm, ZERO_PROFILE,
                                           feedrate=CAL_FEEDRATE,
                                           step_mm=CAL_STEPS[0])
                work_zero_device_z = control.load_zero()
                actual_xyze = control.position()
                x, y, z, e = actual_xyze
                limits = (-95.0, 95.0, 240.0, 360.0,
                          REAL_SAFE_RADIUS[0], REAL_SAFE_RADIUS[1])
                x, y, z, _ = stage_from_current_position(
                    arm, cancel, messages, actual_xyze,
                    work_zero_device_z, (x, y), work_zero_device_z + 10.0,
                    limits,
                )
                work_z = control.work_z(z)
                if not (-95 <= x <= 95 and 240 <= y <= 360
                        and work_z is not None and -2 <= work_z <= 15):
                    raise TaskStartError("起笔位置不在安全工作区")
                messages.put(("STEP", 0, "X%.1f Y%.1f Z%.1f" % (x, y, work_z)))
                for number, cmd in enumerate(commands, 1):
                    if cancel.is_set():
                        messages.put(("STOPPED", number - 1, "M410 requested"))
                        return
                    if number == 1:
                        messages.put(("MOTION_STARTED", 0, ""))
                    arm.send(device_gcode(cmd, work_zero_device_z), timeout_s=15.0)
                    if number == 1 or number % 25 == 0 or number == len(commands):
                        messages.put(("STEP", number, cmd[:32]))
                if cancel.is_set():
                    messages.put(("STOPPED", len(commands), "M410 requested"))
                    return
                arm.send("M400", timeout_s=180.0)
                if cancel.is_set():
                    messages.put(("STOPPED", len(commands), "M410 requested"))
                    return
        elif task.mode == "SIM MOTION":
            position = {"X": 0.0, "Y": 300.0, "Z": 0.0}
            for number, cmd in enumerate(commands, 1):
                if cancel.is_set():
                    messages.put(("STOPPED", number - 1, ""))
                    return
                opcode, *words = cmd.split()
                if MOTION.fullmatch(opcode):
                    for word in words:
                        match = WORD.fullmatch(word)
                        axis = match.group(1)
                        if axis in position:
                            position[axis] = float(match.group(2))
                if number == 1 or number == len(commands) or number % 25 == 0:
                    xyz = "X%.0f Y%.0f Z%.0f" % (
                        position["X"], position["Y"], position["Z"])
                    messages.put(("STEP", number, xyz))
                if number % 25 == 0:
                    time.sleep(0.02)
        messages.put(("DONE", len(commands), digest))
    except Exception as exc:
        traceback.print_exc()
        if task.mode in ("REAL MOTION", "PIPELINE MOTION"):
            request_quickstop(messages)
        detail = str(exc) if isinstance(exc, (TaskStartError, ValueError)) else (
            type(exc).__name__ + ": " + str(exc))
        messages.put(("ERROR", 0, detail[:160]))


def jog_rail(arm, delta: float, cancel: threading.Event):
    """Jog E independently of the arm's XYZ position and paper-Z zero."""
    from dexarm.gcode_loader import read_position
    from dexarm.manual import ManualControlError

    arm.send("M82")  # E absolute; G90 alone does not guarantee this on Marlin.
    calibration = arm.send("M503").text
    steps = re.search(r"M92[^\n]*\bE([\d.]+)", calibration)
    if not steps or abs(float(steps.group(1)) - RAIL_E_STEPS) > 0.001:
        arm.send(f"M92 E{RAIL_E_STEPS:g}")
        calibration = arm.send("M503").text
        steps = re.search(r"M92[^\n]*\bE([\d.]+)", calibration)
    if not steps or abs(float(steps.group(1)) - RAIL_E_STEPS) > 0.001:
        raise ManualControlError("E步距设置失败")
    if "conveyor belt stop" not in arm.send("M2014").text.lower():
        raise ManualControlError("传送带未停止")
    current = read_position(arm)
    if not math.isfinite(delta) or delta == 0 or abs(delta) > 20.0:
        raise ManualControlError("E单步超出20mm")
    target = current[3] + delta
    remaining = delta
    while abs(remaining) > 0.0001:
        if cancel.is_set():
            return None
        segment = math.copysign(min(abs(remaining), RAIL_JOG_SEGMENT_MM), remaining)
        expected_e = current[3] + segment
        arm.move_to(e=expected_e, feedrate=RAIL_JOG_FEEDRATE, timeout_s=30)
        arm.sync(timeout_s=60)
        deadline = time.monotonic() + 60.0
        while True:
            if cancel.is_set():
                return None
            measured = read_position(arm)
            if math.dist(measured[:3], current[:3]) > 0.4:
                raise ManualControlError("E点动时 XYZ 意外移动")
            if abs(measured[3] - expected_e) <= 0.05:
                current = measured
                break
            if time.monotonic() >= deadline:
                raise ManualControlError("E未到位，检查滑轨")
            time.sleep(0.2)
        remaining = target - current[3]
    return current


def calibrate(action: str, step: float, cancel: threading.Event,
              messages: queue.Queue):
    try:
        with claim_keypad():
            if cancel.is_set():
                messages.put(("CAL_STOPPED", action, None, None, None))
                return
            _calibrate(action, step, cancel, messages)
    except Exception as exc:
        messages.put(("CAL_ERROR", action, None, None,
                      (type(exc).__name__ + ": " + str(exc))[:100]))


def preempt_web():
    with claim_keypad():
        pass


def _calibrate(action: str, step: float, cancel: threading.Event,
               messages: queue.Queue):
    """Run one calibration operation; only the menu worker opens the configured UART."""
    try:
        sys.path.insert(0, "/opt/dexarm")
        from dexarm.arm import DexArm
        from dexarm.manual import ManualController

        with DexArm(ARM_PORT, baudrate=ARM_BAUD) as arm:
            control = ManualController(arm, ZERO_PROFILE,
                                       feedrate=CAL_FEEDRATE, step_mm=step)
            control.prepare()
            if cancel.is_set():
                messages.put(("CAL_STOPPED", action, None, None, None))
                return
            if action == "STATUS":
                position = control.position()
                saved_z = None
            elif action in ("JOG_Z_PLUS", "JOG_Z_MINUS"):
                delta = step if action == "JOG_Z_PLUS" else -step
                position = control.jog("z", delta)
                saved_z = None
            elif action in ("JOG_E_PLUS", "JOG_E_MINUS"):
                delta = step if action == "JOG_E_PLUS" else -step
                position = jog_rail(arm, delta, cancel)
                saved_z = None
                if position is None:
                    messages.put(("CAL_STOPPED", action, None, None, saved_z))
                    return
            elif action == "SET_ZERO":
                saved_z = control.zero_at_current()
                position = control.position()
            else:
                raise ValueError("unknown calibration action")
        if cancel.is_set():
            messages.put(("CAL_STOPPED", action, None, None, saved_z))
        else:
            messages.put(("CAL_OK", action, position[2], position[3], saved_z))
    except Exception as exc:
        messages.put(("CAL_ERROR", action, None, None,
                      (type(exc).__name__ + ": " + str(exc))[:100]))


def request_quickstop(messages: queue.Queue):
    """Best-effort M410 during a manual jog or task motion."""
    if snapshot()["owner"] != "keypad":
        return
    try:
        import serial

        with serial.Serial(ARM_PORT, ARM_BAUD, timeout=0.05,
                           write_timeout=1, xonxoff=False, rtscts=False,
                           dsrdtr=False) as link:
            link.write(b"M410\r\n")
            link.flush()
        messages.put(("CAL_STOP_TX", "M410 sent"))
    except Exception as exc:
        messages.put(("CAL_STOP_TX", "M410 failed: " + str(exc)[:50]))


def service_active(name):
    return subprocess.run(["systemctl", "is-active", "--quiet", name],
                          check=False).returncode == 0


def load_wifi_setup():
    directory = "/opt/writeapi"
    if not (Path(directory) / "oled_wifi_setup.py").is_file():
        return None
    sys.path.insert(0, directory)
    try:
        from oled_wifi_setup import WifiSetup
        return WifiSetup()
    except ImportError:
        print("OLED Wi-Fi setup module unavailable", flush=True)
        return None
    finally:
        sys.path.remove(directory)


def main():
    tasks = load_tasks()
    wifi_setup = load_wifi_setup()
    old_screen_service = service_active(BASE_SERVICE)
    scanner = None
    cancel = threading.Event()
    messages = queue.Queue()
    cal_cancel = threading.Event()
    cal_messages = queue.Queue()
    cal_busy = None
    cal_step_index = 0
    cal_device_z = None
    cal_device_e = None
    cal_active = False
    cal_note = "READY"
    cal_note_until = 0.0
    cal_hint_index = 0
    cal_hint_changed = time.monotonic()
    list_hint_index = 0
    list_hint_changed = time.monotonic()
    view = "LIST"
    index = 0
    hold_k1_at = None
    hold_k13_at = None
    pressed_keys = set()
    valid_single_keys = set()
    last_step = 0
    run_total = 0
    last_reply = ""
    result = ""
    screen = None
    next_task_refresh = 0.0
    inventory_signature = task_inventory_signature()
    motion_in_progress = False
    shared_epoch = snapshot()["epoch"]

    def start_cal(action):
        nonlocal cal_busy, cal_cancel, cal_note, cal_note_until, view
        if cal_busy is not None:
            return
        cal_cancel = threading.Event()
        cal_busy = action
        cal_note = {"STATUS": "正在查询", "JOG_Z_PLUS": "Z轴上移",
                    "JOG_Z_MINUS": "Z轴下移", "JOG_E_PLUS": "E轴向X+",
                    "JOG_E_MINUS": "E轴向X-", "SET_ZERO": "正在设零"}.get(
                        action, "处理中")
        cal_note_until = time.monotonic() + 2.5
        view = "CAL"
        threading.Thread(target=calibrate,
                         args=(action, CAL_STEPS[cal_step_index],
                               cal_cancel, cal_messages), daemon=True).start()

    try:
        if old_screen_service:
            subprocess.run(["systemctl", "stop", BASE_SERVICE], check=True)
        screen = OLEDText()
        scanner = subprocess.Popen([SCANNER], stdout=subprocess.PIPE,
                                   stderr=subprocess.STDOUT, text=True,
                                   bufsize=1, start_new_session=True)
        while True:
            if scanner.poll() is not None:
                raise RuntimeError("keypad scanner exited")
            now = time.monotonic()
            shared = snapshot()
            if shared["epoch"] != shared_epoch:
                shared_epoch = shared["epoch"]
                if shared["last_owner"] == "web":
                    cal_active = False
                    cal_device_z = None
                    cal_device_e = None
                    cal_note = "网页操作后请重设Z0"
                    cal_note_until = now + 3.0
            if view == "LIST" and now >= next_task_refresh:
                current_signature = task_inventory_signature()
                if current_signature != inventory_signature:
                    previous_name = tasks[index].name if tasks else None
                    tasks = load_tasks()
                    inventory_signature = task_inventory_signature()
                    if previous_name is not None:
                        index = next((i for i, task in enumerate(tasks)
                                      if task.name == previous_name), 0)
                    else:
                        index = 0
                next_task_refresh = now + 1.0
            try:
                while True:
                    kind, number, info = messages.get_nowait()
                    print(f"TASK {kind} {number} {info}", flush=True)
                    if kind == "RENDER":
                        run_total = 0
                        last_reply = "正在生成G-code"
                    elif kind == "TOTAL":
                        run_total = number
                    elif kind == "MOTION_STARTED":
                        motion_in_progress = True
                    elif kind == "REPLY":
                        last_step = number
                        last_reply = info
                    elif kind == "STEP":
                        last_step = number
                        last_reply = info
                    elif kind in ("DONE", "STOPPED", "ERROR"):
                        last_step = number
                        result = kind
                        if kind == "ERROR":
                            last_reply = info
                        motion_in_progress = False
                        view = "RESULT"
            except queue.Empty:
                pass

            try:
                while True:
                    event = cal_messages.get_nowait()
                    print("CAL", event, flush=True)
                    kind = event[0]
                    if kind == "CAL_STOP_TX":
                        cal_note = "已发送停止"
                        cal_note_until = time.monotonic() + 2.5
                        continue
                    _, action, device_z, device_e, info = event
                    cal_busy = None
                    if kind == "CAL_OK":
                        cal_device_z = device_z
                        cal_device_e = device_e
                        if action == "SET_ZERO":
                            cal_active = True
                        cal_note = {"STATUS": "状态已更新", "JOG_Z_PLUS": "Z已上移",
                                    "JOG_Z_MINUS": "Z已下移", "JOG_E_PLUS": "E已向X+",
                                    "JOG_E_MINUS": "E已向X-", "SET_ZERO": "Z零点已设置"}.get(
                                        action, "操作完成")
                    elif kind == "CAL_STOPPED":
                        cal_device_z = None
                        cal_device_e = None
                        cal_note = "已停止，请复查坐标"
                    else:
                        cal_device_z = None
                        cal_device_e = None
                        cal_note = str(info).split(": ", 1)[-1] or "轴控制出错"
                        print("CAL ERROR:", info, flush=True)
                    cal_note_until = time.monotonic() + 3.0
            except queue.Empty:
                pass

            task = tasks[index] if tasks else None
            if wifi_setup is not None and view == "LIST" and not pressed_keys and shared["owner"] != "web":
                wifi_lines = wifi_setup.poll(now)
                if wifi_lines is not None:
                    draw(screen, *wifi_lines)
                    if select.select([scanner.stdout], [], [], 0.08)[0]:
                        event = KEY_EVENT.fullmatch(scanner.stdout.readline().strip())
                        if event and event.groups() == ("4", "UP"):
                            wifi_setup.dismiss()
                    continue
            if view == "CAL":
                now = time.monotonic()
                if now - cal_hint_changed >= 2.5:
                    cal_hint_index = (cal_hint_index + 1) % len(CAL_HINTS)
                    cal_hint_changed = now
                device_line = ("Z%.1f E%.1f" % (cal_device_z, cal_device_e)
                               if cal_device_z is not None and cal_device_e is not None
                               else "Z/E坐标未知")
                zero_label = "已设" if cal_active else "待设"
                step_line = "步长 %g Z0%s" % (CAL_STEPS[cal_step_index], zero_label)
                footer = (cal_note if now < cal_note_until else CAL_HINTS[cal_hint_index])
                draw(screen, "Z/E轴控 K4返", device_line, step_line, footer)
            elif task is None:
                footer = "WiFi未连 插键盘" if wifi_setup and wifi_setup.offline else ""
                draw(screen, "没有任务", "请放入G-code", "K12轴控制", footer)
            elif view == "LIST":
                now = time.monotonic()
                if now - list_hint_changed >= 3.0:
                    list_hint_index = (list_hint_index + 1) % len(LIST_HINTS)
                    list_hint_changed = now
                hint = ("WiFi未连 插键盘" if wifi_setup and wifi_setup.offline and list_hint_index == 1
                        else LIST_HINTS[list_hint_index])
                if shared["owner"] == "web":
                    draw(screen, "网页控制中", "机械臂由网页操作", "按K5停止网页动作", "结束后重新设Z0")
                else:
                    draw(screen, f"任务 {index+1}/{len(tasks)}",
                         scrolling_title(screen, task_title(task), now),
                         task_summary(task), hint)
            elif view == "DETAIL":
                now = time.monotonic()
                if task.mode in ("REAL MOTION", "PIPELINE MOTION") and not cal_active:
                    detail_hint = "先K12设置Z0"
                elif task.pipeline_text:
                    detail_hint = "长按K1生成并执行"
                elif task.mode == "BLOCKED":
                    detail_hint = "滑轨范围不足，禁止执行"
                else:
                    detail_hint = "K1长按启动 K4返"
                draw(screen, "任务详情", scrolling_title(screen, task_title(task), now),
                     task_summary(task), detail_hint)
            elif view == "RUN":
                now = time.monotonic()
                if task.mode == "PIPELINE MOTION":
                    run_title = "正在生成G-code" if run_total == 0 else "真实书写中"
                    progress = f"轨迹 {last_step}/{run_total}"
                else:
                    run_title = "真实书写中" if task.mode == "REAL MOTION" else "正在仿真"
                    progress = f"进度 {last_step}/{len(task.commands)}"
                draw(screen, run_title, scrolling_title(screen, task_title(task), now),
                     progress, "K5/K16停止")
            elif view == "RESULT":
                now = time.monotonic()
                result_title = {"DONE": "任务完成", "STOPPED": "任务已取消",
                                "ERROR": "任务出错", "INVALID": "文件错误"}.get(
                                    result, "任务结束")
                if result == "ERROR":
                    result_detail = scrolling_title(screen, last_reply, now)
                elif task.pipeline_text:
                    result_detail = f"轨迹 {last_step}/{run_total}"
                else:
                    result_detail = f"进度 {last_step}/{len(task.commands)}"
                draw(screen, result_title, scrolling_title(screen, task_title(task), now),
                     result_detail, "K4返回")

            readable, _, _ = select.select([scanner.stdout], [], [], 0.08)
            if not readable:
                continue
            line = scanner.stdout.readline().strip()
            match = KEY_EVENT.fullmatch(line)
            if match is None:
                if line:
                    print(line, flush=True)
                continue
            key = int(match.group(1))
            edge = match.group(2)
            if edge == "DOWN":
                if key not in pressed_keys:
                    pressed_keys.add(key)
                    if len(pressed_keys) == 1:
                        valid_single_keys.add(key)
                    else:
                        valid_single_keys.clear()
                if key == 1:
                    hold_k1_at = time.monotonic()
                if key == 13:
                    hold_k13_at = time.monotonic()
                if key in (5, 16):
                    if view == "RUN":
                        cancel.set()
                        if motion_in_progress:
                            threading.Thread(target=request_quickstop,
                                             args=(cal_messages,), daemon=True).start()
                    elif view == "CAL" and cal_busy in (
                            "JOG_Z_PLUS", "JOG_Z_MINUS", "JOG_E_PLUS", "JOG_E_MINUS"):
                        cal_cancel.set()
                        cal_note = "STOP REQUESTED"
                        threading.Thread(target=request_quickstop,
                                         args=(cal_messages,), daemon=True).start()
                    elif shared["owner"] == "web":
                        threading.Thread(target=preempt_web, daemon=True).start()
                continue
            single_release = key in valid_single_keys and len(pressed_keys) == 1
            pressed_keys.discard(key)
            valid_single_keys.discard(key)
            if edge != "UP" or not single_release:
                continue
            if view == "CAL":
                if cal_busy is not None:
                    continue
                if key == 4:
                    view = "LIST"
                elif key == 14:
                    cal_step_index = (cal_step_index + 1) % len(CAL_STEPS)
                    cal_note = "步长已切换"
                    cal_note_until = time.monotonic() + 2.5
                elif key == 9:
                    start_cal("STATUS")
                elif key == 11:
                    start_cal("JOG_Z_PLUS")
                elif key == 7:
                    start_cal("JOG_Z_MINUS")
                elif key == 10:
                    start_cal("JOG_E_PLUS")
                elif key == 6:
                    start_cal("JOG_E_MINUS")
                elif key == 13:
                    held = time.monotonic() - hold_k13_at if hold_k13_at else 0
                    hold_k13_at = None
                    if held >= 1.5:
                        start_cal("SET_ZERO")
                    else:
                        cal_note = "长按1.5秒设零"
                        cal_note_until = time.monotonic() + 2.5
                continue
            if key == 12 and view == "LIST":
                start_cal("STATUS")
                continue
            if key == 15 and view == "LIST" and wifi_setup is not None:
                wifi_setup.poll(force=True)
                continue
            if not tasks:
                continue
            if key == 1:
                held = time.monotonic() - hold_k1_at if hold_k1_at else 0
                hold_k1_at = None
                if view == "LIST":
                    view = "DETAIL"
                elif view == "DETAIL" and held >= 1.0:
                    if task.mode == "INVALID":
                        result, last_reply, view = "INVALID", task.error, "RESULT"
                    elif task.mode == "BLOCKED":
                        result, last_reply, view = "ERROR", task.error, "RESULT"
                    elif task.mode in ("REAL MOTION", "PIPELINE MOTION") and not cal_active:
                        result, last_reply, view = "ERROR", "请先K12设置Z0", "RESULT"
                    else:
                        cancel.clear()
                        last_step = 0
                        run_total = 0
                        last_reply = ""
                        motion_in_progress = False
                        threading.Thread(target=run_task,
                                         args=(task, cancel, messages),
                                         daemon=True).start()
                        view = "RUN"
            elif key == 4 and view in ("DETAIL", "RESULT"):
                view = "LIST"
            elif view == "LIST" and key in (2, 3):
                index = (index + (1 if key == 2 else -1)) % len(tasks)
    finally:
        if wifi_setup is not None:
            wifi_setup.close()
        cancel.set()
        cal_cancel.set()
        if view == "RUN" and motion_in_progress:
            request_quickstop(cal_messages)
        if cal_busy in ("JOG_Z_PLUS", "JOG_Z_MINUS", "JOG_E_PLUS", "JOG_E_MINUS"):
            request_quickstop(cal_messages)
        if scanner is not None and scanner.poll() is None:
            scanner.terminate()
            try:
                scanner.wait(timeout=3)
            except subprocess.TimeoutExpired:
                scanner.kill()
                scanner.wait()
        if screen is not None:
            screen.close()
        if old_screen_service:
            subprocess.run(["systemctl", "start", BASE_SERVICE], check=False)


def on_term(_signum, _frame):
    raise KeyboardInterrupt


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, on_term)
    try:
        main()
    except KeyboardInterrupt:
        print("task menu stopped", flush=True)
    except Exception as exc:
        print("task menu failed: %s" % exc, file=sys.stderr, flush=True)
        raise
