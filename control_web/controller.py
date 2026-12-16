"""Serialized web operations for a dedicated DexArm serial port."""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field, replace
import hashlib
import json
import math
from pathlib import Path
import re
import threading
import time
import shutil
import tempfile

from dexarm.arm import DexArm
from dexarm.gcode_loader import (
    Settings, UserStopped, compile_gcode, map_paper_coordinates, read_position, stream_file,
)
from dexarm.transport import TimeoutError_
from shared_control import claim_web, keypad_requested, snapshot
from custom_tasks import build_custom_task

HOME = (0.0, 300.0, 0.0)
MOVE_ACTIONS = {"home", "jog", "write"}
LEASE_SECONDS = 12
JOG_STEPS = (0.1, 0.5, 1.0, 5.0, 10.0, 20.0)
JOG_FEEDRATES = {
    "z": (600, 1200, 2400, 4200, 6000),
    "e": (240, 480, 720, 960, 1200),
}
DEFAULT_JOG_SPEED = 4
MAX_PLAN_BYTES = 64_000
MAX_GCODE_BYTES = 1_000_000


@dataclass(frozen=True)
class Task:
    id: str
    label: str
    text: str
    variant: str
    kind: str
    path: Path
    digest: str
    workspace: str
    initial: tuple[float, ...]
    travel: float

    def view(self):
        return {"id": self.id, "label": self.label, "text": self.text,
                "variant": self.variant, "kind": self.kind, "travel": self.travel}


def load_task(path: Path) -> Task:
    plan_path = path.with_name("task.plan.json")
    if (path.parent.is_symlink() or path.is_symlink() or plan_path.is_symlink()
            or plan_path.stat().st_size > MAX_PLAN_BYTES or path.stat().st_size > MAX_GCODE_BYTES):
        raise ValueError("任务文件格式或大小无效")
    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    if (not isinstance(plan, dict) or plan.get("schema") != 1 or plan.get("task_id") != path.parent.name
            or plan.get("coordinate_system") != "paper_zero" or plan.get("gcode_file") != "task.gcode"
            or plan.get("return_to_origin") is not True
            or plan.get("kind") == "custom" and plan.get("custom_layout_version") != 2
            or plan.get("workspace") == "front_fu" and plan.get("kind") != "fu"):
        raise ValueError("任务计划无效")
    payload = path.read_bytes()
    digest = hashlib.sha256(payload).hexdigest()
    if digest != plan["gcode_sha256"]:
        raise ValueError("任务 GCode 与计划的哈希不符")
    initial = tuple(float(value) for value in plan["initial_work_xyze"])
    travel = float(plan["rail_required_travel_mm"])
    if (len(initial) != 4 or initial[:2] != HOME[:2] or initial[3] != 0
            or not 0 <= travel <= 1000 or plan.get("rail_origin_work_mm", 0) != 0
            or plan.get("paper_z", 0) != 0):
        raise ValueError("任务起点或滑轨范围不受网页控制器支持")
    settings = Settings(paper_z=0, initial=initial, e_min=0, e_max=travel or 1,
                        workspace=plan["workspace"])
    _, summary = compile_gcode(payload.decode("utf-8-sig"), settings)
    if math.dist(summary["final_xyze"], initial) > 0.001 or summary["bounds"]["E"][1] > travel:
        raise ValueError("任务超出声明的滑轨范围或未回到起点")
    text = plan.get("text") or path.parent.name
    kind = plan.get("kind")
    variant = {"upper": "上联", "lower": "下联"}.get(plan.get("role"), "")
    if kind == "fu":
        fonts = {"ma_shan_zheng": "马善政", "zhi_mang_xing": "志莽行",
                 "liu_jian_mao_cao": "刘建毛草", "long_cang": "龙藏体", "lxgw_wenkai": "霞鹜文楷"}
        variant = next((name for suffix, name in fonts.items() if path.parent.name.endswith(suffix)), path.parent.name)
    category = {"fu": "single", "couplet_line": "couplet", "custom": "custom"}.get(kind, "phrase")
    return Task(path.parent.name, text + (f"（{variant}）" if variant else ""), text, variant, category, path,
                digest, settings.workspace, initial, travel)


@dataclass
class Operation:
    name: str
    owner: tuple[str, str]
    last_seen: float = field(default_factory=time.monotonic)
    cancelled: threading.Event = field(default_factory=threading.Event)
    done: threading.Event = field(default_factory=threading.Event)
    arm: DexArm | None = None
    moved: bool = False
    serial_claim: object = None


class Controller:
    def __init__(self, mode, port, baud, task_dir, run_dir, arm_factory=DexArm):
        self.mode = mode
        self.settings = Settings(port=port, baudrate=baud)
        self.task_dir = task_dir
        self.run_dir = run_dir
        self.arm_factory = arm_factory
        self.lock = threading.RLock()
        self.lines = deque(maxlen=150)
        self.tasks = {}
        self.failures = {}
        for path in sorted([*task_dir.glob("*/task.gcode"),
                            *(run_dir / "custom_tasks").glob("*/task.gcode")]):
            try:
                task = load_task(path)
                self.tasks[task.id] = task
            except (ValueError, TypeError, KeyError, OSError, OverflowError) as exc:
                self.failures[path.parent.name] = str(exc)
        self.operation = None
        self.position = None
        self.paper_z = None
        self.message = ("请先读取机械臂位置。" if port else
                        "接上机械臂后，请选择或输入它的 COM 口。")
        self.progress = None
        self.identity = None
        self.report = None
        self.shared_epoch = snapshot()["epoch"] if mode == "k230" else 0
        self._restored_position = None
        resume = run_dir / "resume-state.json"
        if mode == "k230" and resume.is_file():
            try:
                saved = json.loads(resume.read_text(encoding="utf-8"))
                paper = float(saved["paper_z"])
                position = tuple(float(value) for value in saved["position"])
                if (saved["port"] == port and saved["epoch"] == self.shared_epoch
                        and time.time() - float(saved["saved_at"]) < 120
                        and len(position) == 4 and all(math.isfinite(v) for v in (*position, paper))):
                    self.paper_z = paper
                    self._restored_position = position
                    self.message = "纸面 Z0 已保留；请先读取机械臂位置。"
            except (OSError, ValueError, TypeError, KeyError):
                pass
            resume.unlink(missing_ok=True)

    def register_custom_task(self, text: str, trajectory: bytes) -> Task:
        if self.mode != "k230":
            raise ValueError("仅 K230 可注册自定义书写任务。")
        task_id, payload, plan, preview = build_custom_task(text, trajectory)
        base = self.run_dir / "custom_tasks"
        with self.lock:
            base.mkdir(parents=True, exist_ok=True)
            target = base / task_id
            if not target.exists():
                temporary = Path(tempfile.mkdtemp(prefix=".custom-", dir=base))
                try:
                    (temporary / "task.gcode").write_bytes(payload)
                    (temporary / "task.plan.json").write_text(
                        json.dumps(plan, ensure_ascii=False), encoding="utf-8")
                    (temporary / "preview.svg").write_bytes(preview)
                    temporary.rename(target)
                finally:
                    if temporary.exists():
                        shutil.rmtree(temporary)
            task = load_task(target / "task.gcode")
            if task.digest != plan["gcode_sha256"]:
                raise ValueError("同名书写任务内容不一致。")
            self.tasks[task.id] = task
            return task

    def _shared_status(self):
        if self.mode != "k230":
            return False
        shared = snapshot()
        if shared["epoch"] != self.shared_epoch:
            self.shared_epoch = shared["epoch"]
            if shared["last_owner"] == "keypad":
                self.position = None
                self.paper_z = None
                self._restored_position = None
                self.message = "实体按键操作后，请重新读取位置并设置纸面 Z0。"
        return shared["keypad_pending"] or shared["owner"] == "keypad"

    def log(self, line):
        with self.lock:
            self.lines.append(line)

    def state(self, owner=None):
        with self.lock:
            physical_busy = self._shared_status()
            operation = self.operation
            if operation and operation.owner == owner:
                operation.last_seen = time.monotonic()
            return {
                "mode": self.mode, "busy": operation is not None,
                "physical_busy": physical_busy,
                "port_configured": bool(self.settings.port),
                "port": self.settings.port,
                "action": operation.name if operation else None,
                "stopping": operation.cancelled.is_set() if operation else False,
                "position": self.position, "paper_z": self.paper_z,
                "message": self.message, "progress": self.progress,
                "tasks": [task.view() for task in self.tasks.values()],
            }

    def select_port(self, port):
        if not isinstance(port, str) or not re.fullmatch(r"COM[1-9][0-9]{0,4}", port.strip(), re.IGNORECASE | re.ASCII):
            raise ValueError("请输入 Windows COM 口，例如 COM3。")
        port = port.strip().upper()
        with self.lock:
            if self.operation is not None:
                raise RuntimeError("设备正在执行操作，请结束后再切换串口。")
            if port != self.settings.port:
                self.settings = replace(self.settings, port=port)
                self.position = self.paper_z = self.identity = self.progress = self.report = None
                self.lines.clear()
                self.message = f"已选择 {port}，请点击「读取位置」。"

    def diagnostics(self):
        with self.lock:
            return {
                "port": self.settings.port, "baud": self.settings.baudrate,
                "identity": self.identity, "task_dir": str(self.task_dir),
                "run_dir": str(self.run_dir), "report": self.report,
                "rejected_tasks": self.failures, "serial": list(self.lines),
                "loaded_tasks": [{"label": task.label, "sha256": task.digest, "travel_mm": task.travel}
                                 for task in self.tasks.values()],
                "lease_seconds": LEASE_SECONDS,
            }

    def start(self, action, owner, data):
        if not self.settings.port:
            raise ValueError("未指定机械臂的 USB 串口。")
        if action not in {"read", "zero", *MOVE_ACTIONS}:
            raise ValueError("不支持此操作")
        if action in {"home", "write", "zero"} and data.get("confirmed") is not True:
            raise ValueError("请先确认现场条件")
        args = ()
        if action == "jog":
            axis, delta = data.get("axis"), data.get("delta")
            speed_level = data.get("speed_level", DEFAULT_JOG_SPEED)
            if (axis not in ("z", "e") or type(delta) not in (int, float)
                    or not math.isfinite(delta) or abs(delta) not in JOG_STEPS):
                raise ValueError("点动参数无效")
            if type(speed_level) is not int or not 1 <= speed_level <= 5:
                raise ValueError("移动速度须为 1 到 5 档")
            args = axis, delta, speed_level
        if action == "write":
            task_id = data.get("task")
            if not isinstance(task_id, str) or task_id not in self.tasks:
                raise ValueError("请选择有效书写任务")
            args = (self.tasks[task_id],)
        with self.lock:
            if self._shared_status():
                raise RuntimeError("实体按键正在使用机械臂，请稍后再试。")
            if self.operation is not None:
                raise RuntimeError("设备正在执行一项操作")
            operation = Operation(action, owner)
            if self.mode == "k230":
                operation.serial_claim = claim_web()
                operation.serial_claim.__enter__()
                self.shared_epoch = snapshot()["epoch"]
            self.operation = operation
            self.message = "正在读取设备并检查前置条件…"
            self.progress = None
            if action == "write":
                self.report = None
            try:
                threading.Thread(target=self._run, args=(operation, args), daemon=True).start()
                if action in MOVE_ACTIONS or self.mode == "k230":
                    threading.Thread(target=self._watch, args=(operation,), daemon=True).start()
            except Exception:
                self.operation = None
                if operation.serial_claim:
                    operation.serial_claim.__exit__(None, None, None)
                raise

    def _watch(self, operation):
        while not operation.done.wait(0.2):
            if self.mode == "k230" and keypad_requested():
                self.stop("实体按键优先", expected=operation)
            with self.lock:
                expired = time.monotonic() - operation.last_seen > LEASE_SECONDS
            if expired and operation.name in MOVE_ACTIONS:
                self.stop("浏览器连接超时", expected=operation)
                return

    def stop(self, reason="用户请求停止", expected=None):
        with self.lock:
            operation = self.operation
            if (operation is None or operation.name not in MOVE_ACTIONS
                    or operation.cancelled.is_set() or expected not in (None, operation)):
                return False
            operation.cancelled.set()
            self.message = reason + "，正在停止…"
            arm = operation.arm if operation.moved else None
        if arm:
            try:
                arm.transport.request_quickstop()
            except Exception as exc:
                self.log(f"M410 发送失败：{exc}")
        return True

    @staticmethod
    def _check(operation):
        if operation.cancelled.is_set():
            raise UserStopped("已请求停止；请检查现场，再读取实际位置。")

    def _begin_motion(self, operation):
        with self.lock:
            self._check(operation)
            operation.moved = True

    def _run(self, operation, args):
        with self.lock:
            self.lines.clear()
        try:
            self._check(operation)
            with self.arm_factory(self.settings.port, baudrate=self.settings.baudrate,
                                  default_timeout=5, logger=self.log) as arm:
                operation.arm = arm
                try:
                    position = self._execute(operation, arm, args)
                    self._check(operation)
                except Exception:
                    if operation.moved:
                        try:
                            arm.transport.request_quickstop()
                        except Exception as exc:
                            self.log(f"M410 发送失败：{exc}")
                    raise
                with self.lock:
                    self.position = position
                    self.message = {
                        "read": "位置已读取。", "zero": "纸面 Z0 已设定。",
                        "home": "机械臂已归位。纸面 Z0 已保留。",
                        "jog": "点动已完成。", "write": "书写已完成。",
                    }[operation.name]
        except Exception as exc:
            with self.lock:
                self.log(f"{type(exc).__name__}: {exc}")
                if operation.cancelled.is_set():
                    self.message = "已请求停止。请现场确认设备停稳，再重新读取位置并设零。"
                    self.paper_z = None
                elif isinstance(exc, TimeoutError_) and operation.name == "write":
                    self.message = "串口应答超时，书写任务已中断。请现场确认机械臂停稳，再重新读取位置并设置纸面 Z0。"
                    self.paper_z = None
                else:
                    self.message = str(exc)
                    if operation.moved or not isinstance(exc, ValueError):
                        self.paper_z = None
                if operation.moved or not isinstance(exc, ValueError):
                    self.position = None
        finally:
            if operation.serial_claim:
                operation.serial_claim.__exit__(None, None, None)
            with self.lock:
                self.operation = None
                operation.done.set()

    def _execute(self, operation, arm, args):
        self._check(operation)
        try:
            identity = (arm.get_firmware_version(), arm.get_hardware_version())
        except TimeoutError_ as exc:
            self.log(str(exc))
            raise RuntimeError("串口已打开，但机械臂没有回应。请检查供电和串口接线，再读取位置。") from exc
        with self.lock:
            self.identity = identity
        if identity != (self.settings.firmware, self.settings.hardware):
            raise RuntimeError("机械臂固件或硬件版本与已验证配置不匹配。")
        arm.sync(timeout_s=10)
        position = read_position(arm)
        self._check(operation)
        with self.lock:
            previous = self.position
            if previous is None and self._restored_position is not None:
                previous = self._restored_position
                self._restored_position = None
            if (previous is not None and (
                    math.dist(position[:3], previous[:3]) > 0.5 or abs(position[3] - previous[3]) > 0.05)):
                self.paper_z = None
            self.position = position
        if operation.name == "read":
            return position
        if operation.name == "zero":
            with self.lock:
                self.paper_z = position[2]
            return position
        if operation.name == "home":
            self._check_offsets(arm)
            self._begin_motion(operation)
            arm.home(timeout_s=60)
            return self._await_position(operation, arm, HOME)
        if operation.name == "jog":
            return self._jog(operation, arm, position, *args)
        return self._write(operation, arm, position, args[0])

    def _await_position(self, operation, arm, expected):
        arm.sync(timeout_s=60)
        deadline = time.monotonic() + 60
        while True:
            self._check(operation)
            measured = read_position(arm)
            e_matches = len(expected) == 3 or abs(measured[3] - expected[3]) <= 0.05
            if e_matches and math.dist(measured[:3], expected[:3]) <= 0.4:
                return measured
            if time.monotonic() >= deadline:
                raise RuntimeError(f"设备未到达目标，实际位置 {measured}")
            operation.cancelled.wait(0.15)

    def _move(self, operation, arm, position, axis, target, speed):
        arm.set_units_mm()
        arm.set_absolute()
        self._begin_motion(operation)
        arm.move_to(**{axis: target, "feedrate": speed}, timeout_s=10)
        expected = list(position)
        expected["xyze".index(axis)] = target
        return self._await_position(operation, arm, expected)

    def _check_offsets(self, arm):
        calibration = arm.send("M503").text
        if not re.search(r"FRONT_MODULE_OFFSET\s*101\.50", calibration):
            raise ValueError("机械臂前端偏移与已验证配置不符。")
        return calibration

    def _jog(self, operation, arm, position, axis, delta, speed_level):
        target = round(position["xyze".index(axis)] + delta, 3)
        feedrate = JOG_FEEDRATES[axis][speed_level - 1]
        if axis == "z":
            self._check_offsets(arm)
            return self._move(operation, arm, position, axis, target, feedrate)
        calibration = self._check_offsets(arm)
        for attempt in range(2):
            steps = re.search(r"M92[^\n]*\bE([\d.]+)", calibration)
            if steps and abs(float(steps.group(1)) - self.settings.e_steps) <= 0.001:
                break
            if attempt == 1:
                raise ValueError("滑轨步距校验失败。")
            arm.send(f"M92 E{self.settings.e_steps:g}")
            calibration = arm.send("M503").text
        if "conveyor belt stop" not in arm.send("M2014").text.lower():
            raise ValueError("传送带未停止。")
        arm.send("M82")
        return self._move(operation, arm, position, axis, target, feedrate)

    def _write(self, operation, arm, position, task):
        checked = load_task(task.path)
        if checked != task:
            raise ValueError("任务已改变，请重启服务重新加载。")
        if self.paper_z is None:
            raise ValueError("请先在实际纸面设置 Z0。")
        paper_z = self.paper_z
        if math.dist(position[:2], HOME[:2]) > 0.25:
            raise ValueError("书写前请归位。")
        if position[2] < paper_z - 0.25:
            raise ValueError("当前位置低于已设纸面，请停止并重新校准。")
        origin_e = position[3]
        expected = (*HOME[:2], round(paper_z + task.initial[2], 3), origin_e)
        settings = replace(self.settings, paper_z=paper_z, initial=expected,
                           workspace=task.workspace, e_min=origin_e, e_max=origin_e + (task.travel or 1))
        payload = task.path.read_bytes()
        if hashlib.sha256(payload).hexdigest() != task.digest:
            raise ValueError("任务在检查后被修改。")
        compile_gcode(map_paper_coordinates(payload.decode("utf-8-sig"), paper_z, origin_e), settings)
        self._check_offsets(arm)
        if abs(position[2] - expected[2]) > 0.25:
            self._move(operation, arm, position, "z", expected[2], 300)
        self._begin_motion(operation)
        report = stream_file(task.path, settings, stop_event=operation.cancelled,
                             progress=self._report_progress, run_root=self.run_dir, expected_sha256=task.digest,
                             work_origin=(paper_z, origin_e), connected_arm=arm)
        with self.lock:
            self.report = {key: report[key] for key in (
                "status", "sha256", "summary", "acknowledged_commands", "verified_commands",
                "final_actual_xyze", "report_path")}
        return tuple(report["final_actual_xyze"])

    def _report_progress(self, data):
        with self.lock:
            self.progress = data
