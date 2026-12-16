"""Private K230 web interface for the source project's run.py pipeline."""

from __future__ import annotations

import json
import hashlib
import io
import os
import math
import platform
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

from flask import Flask, abort, jsonify, render_template, request, send_file, send_from_directory
from PIL import Image, ImageDraw, ImageFont, UnidentifiedImageError

ROOT = Path(__file__).resolve().parent
ENGINE = ROOT / "engine"
sys.path.insert(0, str(ENGINE))
from stage_visuals import render_stage_images  # noqa: E402
from showcase import ensure_preset_assets, preset_items, preset_source  # noqa: E402
from model_keys import (PROVIDER_KEY_NAMES, PROVIDER_LABELS, VISION_PROVIDERS,
                        configured_keys, key_status, load_keys, save_keys)  # noqa: E402
from model_registry import add_profile, list_profiles, remove_profile, resolve_profile  # noqa: E402
from core.keypoint_cache import cache_inventory, load_keypoints  # noqa: E402
from run import analysis_cache, load_config, parse_args  # noqa: E402

DEXARM_ROOT = Path("/opt/dexarm") if Path("/opt/dexarm/dexarm").is_dir() else ROOT.parent / "dexarm_control"
sys.path.insert(0, str(DEXARM_ROOT))
from dexarm.manual import ManualController, ManualControlError  # noqa: E402
from dexarm.simulator import SimulatedArm  # noqa: E402

JOBS_DIR = ROOT / "data" / "jobs"
MANUAL_DIR = ROOT / "data" / "manual_sim"
FONT_FILES = {
    "regular": (Path(os.environ.get("SystemRoot", "C:/Windows")) / "Fonts" / "msyh.ttc"
                if os.name == "nt" else Path("/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc")),
    "caoshu": ROOT / "fonts" / "DuanNingCaoShu-2.ttf",
}
MAX_UPLOAD_BYTES = 8 * 1024 * 1024
MAX_PIXELS = 20_000_000
MAX_PROMPT_CHARS = 20_000
MAX_LOG_BYTES = 256 * 1024
PRESET_SCRIPT = "caoshu"
PRESET_GCODE = "cartesian"
ARTIFACTS = (
    "input.png", "user_prompt.txt", "result_prompt.txt", "result.json",
    "result_raw.png", "result_smooth.png", "result_path.png", "result_depth.png",
    "result.gcode", "result_compare.png", "trajectory.json", "process.log",
)
MODEL_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/+\-]{0,127}\Z")

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = MAX_UPLOAD_BYTES + MAX_PROMPT_CHARS * 4 + 4096
Image.MAX_IMAGE_PIXELS = MAX_PIXELS
jobs: dict[str, dict] = {}
jobs_lock = threading.Lock()
worker_slot = threading.Semaphore(1)
manual_lock = threading.RLock()
manual_control = None


def _manual():
    """One simulation controller per web process; never instantiate DexArm."""
    global manual_control
    if manual_control is None:
        arm = SimulatedArm(MANUAL_DIR / "state.json")
        arm.connect()
        control = ManualController(arm, MANUAL_DIR / "work_height.json")
        control.prepare()
        manual_control = control
    return manual_control


def _manual_state(control):
    x, y, device_z, e = control.position()
    return {
        "mode": "simulation",
        "position": {"x": x, "y": y, "z": device_z, "e": e},
        "work_z": control.work_z(device_z),
        "work_zero_device_z": control.work_zero_device_z,
        "saved_zero_device_z": control.saved_zero(),
        "feedrate": control.feedrate,
        "step_mm": control.step_mm,
    }


def _manual_number(value, name, low, high):
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ManualControlError(f"{name} 必须是数字") from exc
    if not math.isfinite(number) or not low <= number <= high:
        raise ManualControlError(f"{name} 须在 {low:g} 到 {high:g} 之间")
    return number


def _job_dir(job_id: str) -> Path:
    if len(job_id) != 32 or any(c not in "0123456789abcdef" for c in job_id):
        abort(404)
    path = JOBS_DIR / job_id
    if not path.is_dir():
        abort(404)
    return path


def _job_view(job_id: str) -> dict:
    job_dir = _job_dir(job_id)
    with jobs_lock:
        job = jobs.get(job_id)
        if job is None:
            # Completed jobs survive a web-service restart because their
            # artifacts remain on disk. An interrupted worker cannot resume.
            custom = (job_dir / "custom.txt").is_file()
            required = (("result.gcode", "result.json", "result_depth.png") if custom else (
                "result.gcode", "result.json", "result_compare.png",
                "result_raw.png", "result_smooth.png", "result_path.png", "result_depth.png",
            ))
            completed = all((job_dir / name).is_file() for name in required)
            view = {
                "id": job_id,
                "state": "done" if completed else "error",
                "error": None if completed else "任务在网页服务重启前中断，请重新提交",
            }
        else:
            view = {"id": job_id, **job}
    view["files"] = [
        {"name": name, "url": f"/api/jobs/{job_id}/files/{name}"}
        for name in ARTIFACTS if (job_dir / name).is_file()
    ]
    if view["state"] == "done":
        try:
            metadata = json.loads((job_dir / "result.json").read_text(encoding="utf-8")).get("metadata", {})
            view["cache_hit"] = bool(metadata.get("cache_hit"))
            view["result"] = {key: metadata[key] for key in (
                "model", "image_width", "image_height", "total_strokes",
                "analysis_confidence", "prompt_source", "source_image_sha256",
            ) if key in metadata}
        except (OSError, ValueError, AttributeError):
            view["cache_hit"] = False
    return view


def _log(path: Path, message: str) -> None:
    with path.open("a", encoding="utf-8") as stream:
        stream.write(message)
        stream.flush()


def _model_options() -> dict:
    return json.loads((ENGINE / "config.json").read_text(encoding="utf-8"))["providers"]


def _selection(form, *, legacy: bool = False) -> tuple:
    if legacy and not any(key in form for key in (
            "vision_model_id", "vision_provider", "vision_model", "prompt_provider")):
        return None, None, None, None, {}
    providers = _model_options()
    if form.get("vision_model_id"):
        vision, model, vision_key = resolve_profile(form["vision_model_id"], providers)
        if not providers[vision].get("supports_vision"):
            raise ValueError("所选模型不支持图片分析")
        prompt_id = form.get("prompt_model_id", "builtin")
        overrides = {providers[vision]["api_key_env"]: vision_key}
        if prompt_id in {"builtin", "same"}:
            return vision, model, prompt_id, model if prompt_id == "same" else None, overrides
        prompt_provider, prompt_model, prompt_key = resolve_profile(prompt_id, providers)
        env_name = providers[prompt_provider]["api_key_env"]
        if env_name in overrides and overrides[env_name] != prompt_key:
            raise ValueError("同一家服务商的视觉和提示词模型须使用相同密钥")
        overrides[env_name] = prompt_key
        return vision, model, prompt_provider, prompt_model, overrides
    vision = form.get("vision_provider", "astra")
    if (vision not in VISION_PROVIDERS or vision not in providers or
            not providers[vision].get("supports_vision")):
        raise ValueError("视觉模型服务商无效")
    model = form.get("vision_model", "").strip() or providers[vision]["model"]
    if MODEL_PATTERN.fullmatch(model) is None:
        raise ValueError("模型名格式无效")
    prompt = form.get("prompt_provider", "builtin")
    if prompt not in {"builtin", "same"} and prompt not in (
            "deepseek", *VISION_PROVIDERS):
        raise ValueError("提示词模型服务商无效")
    if prompt not in {"builtin", "same"} and prompt not in providers:
        raise ValueError("提示词模型服务商未配置")
    return vision, model, prompt, None, {}


def _render_char(char: str, font_name: str, size: int = 512) -> Image.Image:
    """Match gui.py's direct TTF rendering and centering on white."""
    font_path = FONT_FILES.get(font_name)
    if font_path is None:
        raise ValueError("无效字体")
    if not font_path.is_file():
        raise FileNotFoundError(f"字体尚未安装：{font_name}")
    font = ImageFont.truetype(str(font_path), int(size * .75))
    image = Image.new("L", (size, size), 255)
    draw = ImageDraw.Draw(image)
    box = draw.textbbox((0, 0), char, font=font)
    x = (size - (box[2] - box[0])) / 2 - box[0]
    y = (size - (box[3] - box[1])) / 2 - box[1]
    draw.text((x, y), char, fill=0, font=font)
    return image.convert("RGB")


def _maybe_render_stages(job_dir: Path, gcode: str, step_mm: float) -> None:
    result_path = job_dir / "result.json"
    if not result_path.is_file():
        return
    try:
        result = json.loads(result_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return
    render_stage_images(result, job_dir, gcode_mode=gcode, step_mm=step_mm)


def _run_job(job_id: str, char: str, script: str, gcode: str, step_mm: float,
             prompt: str, source: str, selection: tuple[str | None, str | None, str | None]) -> None:
    job_dir = JOBS_DIR / job_id
    log_path = job_dir / "process.log"
    with worker_slot:
        with jobs_lock:
            jobs[job_id].update(state="running", started_at=time.time())
        output_base = job_dir / "result"
        command = [
            sys.executable, str(ENGINE / "run.py"),
            "--image", str(job_dir / "input.png"), "--char", char,
            "--script", script, "--gcode", gcode, "--step-mm", str(step_mm),
            "--output", str(output_base), "--verbose",
        ]
        if prompt:
            command += ["--prompt-literal", "--prompt", prompt]
        vision, model, prompt_provider, prompt_model, overrides = selection
        if vision:
            command += ["--provider", vision, "--model", model]
            if prompt_provider == "builtin":
                command.append("--skip-design")
            else:
                command += ["--prompt-provider", vision if prompt_provider == "same" else prompt_provider]
                if prompt_model:
                    command += ["--prompt-model", prompt_model]
        _log(log_path, f"[网页] 开始任务：字={char}，输入={source}，书体={script}，GCode={gcode}，步长={step_mm}mm\n")
        _log(log_path, f"[网页] DeepSeek 原始要求：{'用户提供' if prompt else '未填写，使用通用要求'}\n")
        try:
            saved_keys = load_keys()
            secrets = sorted(set(configured_keys(saved_keys).values()) | set(overrides.values()),
                             key=len, reverse=True)
            with subprocess.Popen(
                command, cwd=ENGINE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, encoding="utf-8", errors="replace", bufsize=1,
                env={**os.environ, **saved_keys, **overrides,
                     "PYTHONUNBUFFERED": "1", "PYTHONIOENCODING": "utf-8"},
            ) as process:
                timer = threading.Timer(1200, process.kill)
                timer.start()
                try:
                    assert process.stdout is not None
                    for line in process.stdout:
                        for secret in secrets:
                            line = line.replace(secret, "[已隐藏]")
                        _log(log_path, line)
                        try:
                            _maybe_render_stages(job_dir, gcode, step_mm)
                        except Exception as exc:
                            _log(log_path, f"[网页] 阶段图生成失败：{exc}\n")
                    returncode = process.wait()
                finally:
                    timed_out = not timer.is_alive()
                    timer.cancel()
            _maybe_render_stages(job_dir, gcode, step_mm)
            if timed_out:
                raise RuntimeError("生成超过 20 分钟，已停止")
            if returncode:
                raise RuntimeError(f"生成失败（退出码 {returncode}），请查看下方控制台输出")
            if not output_base.with_suffix(".gcode").is_file():
                raise RuntimeError("程序已结束，但没有生成 GCode；请查看控制台输出")
            if not (job_dir / "result_depth.png").is_file():
                raise RuntimeError("模型流程已结束，但没有生成最终二维轨迹图片")
            _log(log_path, "[网页] 全部阶段已完成。\n")
            with jobs_lock:
                jobs[job_id].update(state="done", finished_at=time.time())
        except Exception as exc:
            _log(log_path, f"[网页] 错误：{exc}\n")
            with jobs_lock:
                jobs[job_id].update(state="error", error=str(exc), finished_at=time.time())


def _run_custom_job(job_id: str, text: str, selection: tuple) -> None:
    job_dir = JOBS_DIR / job_id
    log_path = job_dir / "process.log"
    vision, model, prompt, prompt_model, overrides = selection
    selection_hash = hashlib.sha256(json.dumps([vision, model, prompt, prompt_model]).encode("utf-8")).hexdigest()[:16]
    output = ROOT / "data" / "custom_cache" / selection_hash
    cached_dir = output / f"01_{text}"
    with worker_slot:
        with jobs_lock:
            jobs[job_id].update(state="running", started_at=time.time())
        cache_hit = all((cached_dir / name).is_file() for name in
                        ("vision_upper.json", "result.json", "result.gcode", "preview.png"))
        command = [sys.executable, str(ROOT / "generate_vision_collection.py"),
                   "--text", text, "--output", str(output), "--workers", "1",
                   "--vision-provider", vision, "--vision-model", model,
                   "--prompt-provider", prompt]
        if prompt_model:
            command += ["--prompt-model", prompt_model]
        _log(log_path, f"[网页] 开始自定义书写轨迹：{text}；视觉模型={vision}/{model}；提示词={prompt}\n")
        try:
            saved_keys = load_keys()
            secrets = sorted(set(configured_keys(saved_keys).values()) | set(overrides.values()),
                             key=len, reverse=True)
            with subprocess.Popen(
                command, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, encoding="utf-8", errors="replace", bufsize=1,
                env={**os.environ, **saved_keys, **overrides,
                     "PYTHONUNBUFFERED": "1", "PYTHONIOENCODING": "utf-8"},
            ) as process:
                timer = threading.Timer(1200, process.kill)
                timer.start()
                try:
                    assert process.stdout is not None
                    for line in process.stdout:
                        for secret in secrets:
                            line = line.replace(secret, "[已隐藏]")
                        _log(log_path, line)
                    returncode = process.wait()
                finally:
                    timed_out = not timer.is_alive()
                    timer.cancel()
            if timed_out:
                raise RuntimeError("生成超过 20 分钟，已停止")
            if returncode:
                if "insufficient_user_quota" in log_path.read_text(encoding="utf-8", errors="replace"):
                    raise RuntimeError("视觉模型账户额度不足，请更新密钥或补充额度后重试")
                raise RuntimeError(f"生成失败（退出码 {returncode}），请查看分析日志")
            for source, target in (("result.json", "result.json"),
                                   ("result.gcode", "result.gcode"),
                                   ("preview.png", "result_depth.png"),
                                   ("trajectory.json", "trajectory.json"),
                                   ("source_upper.png", "input.png")):
                shutil.copyfile(cached_dir / source, job_dir / target)
            result_path = job_dir / "result.json"
            result = json.loads(result_path.read_text(encoding="utf-8"))
            result.setdefault("metadata", {})["cache_hit"] = cache_hit
            result_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
            _log(log_path, "[网页] 轨迹和 GCode 已生成；未向机械臂发送指令。\n")
            with jobs_lock:
                jobs[job_id].update(state="done", finished_at=time.time())
        except Exception as exc:
            _log(log_path, f"[网页] 错误：{exc}\n")
            with jobs_lock:
                jobs[job_id].update(state="error", error=str(exc), finished_at=time.time())


@app.get("/")
def index():
    ensure_preset_assets()
    return render_template("showcase.html", presets=preset_items())


@app.get("/advanced")
def advanced():
    return render_template("index.html")


@app.get("/health")
def health():
    return jsonify(status="ok", engine_present=(ENGINE / "run.py").is_file())


@app.get("/api/showcase/diagnostics")
def showcase_diagnostics():
    args = parse_args(["--image", "input.png", "--output", "result",
                       "--script", PRESET_SCRIPT, "--gcode", PRESET_GCODE])
    config = load_config(args.config)
    ensure_preset_assets()
    presets = []
    for item in preset_items():
        args.image = str(preset_source(item["id"]))
        path, image_hash = analysis_cache(args, config, char="", stroke_count=0)
        presets.append({
            "text": item["text"], "cache_hit": load_keypoints(path) is not None,
            "image_sha256": image_hash, "settings_hash": path.stem,
        })
    try:
        keys = key_status()
    except (OSError, ValueError):
        keys = None
    custom_cache = []
    for folder in sorted((ROOT / "data" / "custom_cache").rglob("01_*")):
        result_path = folder / "result.json"
        if not result_path.is_file():
            continue
        try:
            metadata = json.loads(result_path.read_text(encoding="utf-8"))["metadata"]
            custom_cache.append({"text": metadata["title"],
                                 "strokes": metadata["total_strokes"]})
        except (OSError, ValueError, KeyError, TypeError):
            continue
    response = jsonify(
        platform=platform.system(), python=platform.python_version(), provider=args.provider,
        model=args.model, prompt_provider=args.prompt_provider, keys=keys, presets=presets,
        cache=cache_inventory(), custom_cache=custom_cache[:128],
    )
    response.headers["Cache-Control"] = "no-store"
    return response


@app.get("/api/model-keys")
def get_model_keys():
    try:
        response = jsonify(key_status())
    except (OSError, ValueError, json.JSONDecodeError):
        response = jsonify(error="无法读取密钥状态")
        response.status_code = 500
    response.headers["Cache-Control"] = "no-store"
    return response


@app.get("/api/model-providers")
def get_model_providers():
    try:
        configured = key_status()
        providers = _model_options()
        choices = [{"id": name, "label": PROVIDER_LABELS[name],
                    "model": providers[name]["model"],
                    "configured": configured.get(PROVIDER_KEY_NAMES[name], False)}
                   for name in VISION_PROVIDERS
                   if name in providers and providers[name].get("supports_vision")]
        prompt_choices = [{"id": name, "label": PROVIDER_LABELS[name],
                           "model": providers[name]["model"],
                           "configured": configured.get(PROVIDER_KEY_NAMES[name], False)}
                          for name in ("deepseek", *VISION_PROVIDERS) if name in providers]
        response = jsonify(providers=choices, prompt_providers=prompt_choices)
    except (OSError, ValueError, KeyError, TypeError):
        response = jsonify(error="模型配置无法读取")
        response.status_code = 503
    response.headers["Cache-Control"] = "no-store"
    return response


@app.route("/api/models", methods=["GET", "POST"])
def model_profiles():
    if request.method == "POST":
        origin = request.headers.get("Origin")
        if origin and origin.rstrip("/") != request.host_url.rstrip("/"):
            abort(403)
        if request.headers.get("Sec-Fetch-Site") not in (None, "same-origin", "none"):
            abort(403)
        if not request.is_json:
            return jsonify(error="请求须为 JSON"), 415
    try:
        providers = _model_options()
        if request.method == "GET":
            profiles = list_profiles(providers)
        else:
            data = request.get_json()
            if not isinstance(data, dict):
                raise ValueError("模型参数无效")
            if data.get("action") == "add":
                profiles = add_profile(data.get("provider"), data.get("model"),
                                       data.get("api_key"), providers)
            elif data.get("action") == "remove":
                profiles = remove_profile(data.get("id"), providers)
            else:
                raise ValueError("模型操作无效")
        response = jsonify(models=profiles)
    except ValueError as exc:
        response = jsonify(error=str(exc))
        response.status_code = 400
    except (OSError, KeyError, TypeError, json.JSONDecodeError):
        response = jsonify(error="模型配置无法读取或保存")
        response.status_code = 503
    response.headers["Cache-Control"] = "no-store"
    return response


@app.post("/api/model-keys")
def update_model_keys():
    origin = request.headers.get("Origin")
    if origin and origin.rstrip("/") != request.host_url.rstrip("/"):
        abort(403)
    if request.headers.get("Sec-Fetch-Site") not in (None, "same-origin", "none"):
        abort(403)
    if not request.is_json:
        return jsonify(error="请求须为 JSON"), 415
    try:
        response = jsonify(save_keys(request.get_json()))
    except ValueError as exc:
        return jsonify(error=str(exc)), 400
    except (OSError, json.JSONDecodeError):
        return jsonify(error="密钥保存失败"), 500
    response.headers["Cache-Control"] = "no-store"
    return response


@app.get("/api/manual")
def manual_status():
    try:
        with manual_lock:
            return jsonify(_manual_state(_manual()))
    except (OSError, ValueError, ManualControlError) as exc:
        return jsonify(error=f"仿真状态无法读取：{exc}"), 503


@app.post("/api/manual")
def manual_action():
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return jsonify(error="请求须为 JSON 对象"), 400
    action = body.get("action")
    try:
        with manual_lock:
            control = _manual()
            if action == "settings":
                speed = _manual_number(body.get("feedrate"), "速度", 1, 6000)
                step = _manual_number(body.get("step_mm"), "步长", 0.1, 20)
                control.set_feedrate(speed)
                control.set_step(step)
            elif action == "jog":
                axis = body.get("axis")
                direction = body.get("direction")
                if axis not in ("x", "y", "z") or type(direction) is not int or direction not in (-1, 1):
                    raise ManualControlError("点动轴或方向无效")
                control.jog(axis, direction * control.step_mm)
            elif action == "axis":
                axis = body.get("axis")
                if axis not in ("x", "y", "z"):
                    raise ManualControlError("目标轴无效")
                target = _manual_number(body.get("value"), "目标坐标", -1000, 1000)
                control.axis_to(axis, target)
            elif action == "goto":
                x = _manual_number(body.get("x"), "X", -1000, 1000)
                y = _manual_number(body.get("y"), "Y", -1000, 1000)
                work_z = _manual_number(body.get("work_z"), "工作 Z", -1000, 1000)
                control.goto(x, y, work_z)
            elif action == "zero-z":
                control.zero_at_current()
            elif action == "load-zero":
                if control.saved_zero() is None:
                    raise ManualControlError("没有已保存的工作零点")
                control.load_zero()
            elif action == "clear-zero":
                control.clear_zero()
            elif action == "home":
                control.home()
            else:
                raise ManualControlError("未知的手动控制操作")
            return jsonify(_manual_state(control))
    except (ManualControlError, ValueError, TypeError) as exc:
        return jsonify(error=str(exc)), 400
    except OSError as exc:
        return jsonify(error=f"仿真状态无法保存：{exc}"), 503


@app.post("/api/render")
def render_preview():
    char = request.form.get("char", "").strip()
    font_name = request.form.get("font", "regular")
    if len(char) != 1 or not ("\u4e00" <= char <= "\u9fff"):
        return jsonify(error="请输入一个汉字"), 400
    try:
        image = _render_char(char, font_name)
    except (ValueError, OSError) as exc:
        return jsonify(error=str(exc)), 400
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    buffer.seek(0)
    return send_file(buffer, mimetype="image/png", max_age=0)


@app.post("/api/jobs")
def create_job():
    input_mode = request.form.get("input_mode", "upload")
    if input_mode == "custom":
        text = request.form.get("text", "").strip()
        if not 1 <= len(text) <= 8 or any(not "\u4e00" <= char <= "\u9fff" for char in text):
            return jsonify(error="请输入 1 至 8 个汉字，不含空格或标点"), 400
        try:
            selection = _selection(request.form)
            vision, model, prompt_provider, prompt_model, _ = selection
        except (ValueError, OSError, KeyError, TypeError) as exc:
            return jsonify(error=str(exc)), 400
        job_id = uuid.uuid4().hex
        job_dir = JOBS_DIR / job_id
        job_dir.mkdir(parents=True, exist_ok=False)
        if os.name == "posix":
            job_dir.chmod(0o700)
        (job_dir / "custom.txt").write_text(text, encoding="utf-8")
        (job_dir / "process.log").touch()
        with jobs_lock:
            jobs[job_id] = {"state": "queued", "queued_at": time.time(),
                            "source": "自定义文字", "text": text,
                            "vision_provider": vision, "vision_model": model,
                            "prompt_provider": prompt_provider}
        threading.Thread(target=_run_custom_job,
                         args=(job_id, text, selection), daemon=True).start()
        return jsonify(_job_view(job_id)), 202
    char = request.form.get("char", "").strip()
    script = request.form.get("script", PRESET_SCRIPT if input_mode == "preset" else "kaishu")
    gcode = request.form.get("gcode", PRESET_GCODE if input_mode == "preset" else "arc")
    prompt = request.form.get("prompt", "").strip()
    preset_id = request.form.get("preset_id", "")
    font_name = request.form.get("font", "regular")
    upload = request.files.get("image")
    try:
        selection = _selection(request.form, legacy=True)
    except (ValueError, OSError, KeyError, TypeError) as exc:
        return jsonify(error=str(exc)), 400
    if input_mode == "render" and (len(char) != 1 or not ("\u4e00" <= char <= "\u9fff")):
        return jsonify(error="请输入一个汉字"), 400
    if input_mode == "upload" and char and (len(char) != 1 or not ("\u4e00" <= char <= "\u9fff")):
        return jsonify(error="字名须为单个汉字或留空"), 400
    if script not in {"kaishu", "caoshu"} or gcode not in {"arc", "cartesian"}:
        return jsonify(error="书体或坐标模式无效"), 400
    if len(prompt) > MAX_PROMPT_CHARS:
        return jsonify(error="提示词最多 20000 字"), 400
    try:
        step_mm = float(request.form.get("step_mm", "0.5"))
    except ValueError:
        return jsonify(error="步长必须是数字"), 400
    if not 0.05 <= step_mm <= 5.0:
        return jsonify(error="步长须在 0.05 到 5 mm 之间"), 400
    if input_mode not in {"upload", "render", "preset"}:
        return jsonify(error="输入模式无效"), 400
    if input_mode == "upload" and (upload is None or not upload.filename):
        return jsonify(error="请选择一张图片"), 400
    if input_mode == "render":
        try:
            image = _render_char(char, font_name)
        except (ValueError, OSError) as exc:
            return jsonify(error=str(exc)), 400
    if input_mode == "preset":
        source_file = preset_source(preset_id)
        if source_file is None:
            return jsonify(error="成语示例无效"), 400
        ensure_preset_assets()

    job_id = uuid.uuid4().hex
    job_dir = JOBS_DIR / job_id
    job_dir.mkdir(parents=True, exist_ok=False)
    if os.name == "posix":
        try:
            job_dir.chmod(0o700)
        except PermissionError:
            # WSL DrvFs can create the directory but may not allow POSIX chmod.
            if not str(job_dir).startswith("/mnt/"):
                raise
    image_path = job_dir / "input.png"
    try:
        if input_mode == "preset":
            # Use the same PNG bytes on Windows and Linux so existing cache keys match.
            image_path.write_bytes(source_file.read_bytes())
        elif input_mode == "upload":
            with Image.open(upload.stream) as image:
                if image.width * image.height > MAX_PIXELS:
                    raise ValueError("图片尺寸过大")
                image.convert("RGB").save(image_path, format="PNG")
        else:
            image.save(image_path, format="PNG")
    except (UnidentifiedImageError, ValueError, OSError) as exc:
        image_path.unlink(missing_ok=True)
        job_dir.rmdir()
        return jsonify(error=f"图片无法读取：{exc}"), 400
    (job_dir / "user_prompt.txt").write_text(prompt, encoding="utf-8")
    (job_dir / "process.log").touch()
    source = (f"字体渲染（{font_name}）" if input_mode == "render" else
              f"成语示例（{preset_id}）" if input_mode == "preset" else "上传图片")
    with jobs_lock:
        jobs[job_id] = {
            "state": "queued", "queued_at": time.time(), "source": source,
            "script": script, "gcode": gcode, "step_mm": step_mm,
        }
    threading.Thread(target=_run_job,
                     args=(job_id, char, script, gcode, step_mm, prompt, source, selection),
                     daemon=True).start()
    return jsonify(_job_view(job_id)), 202


@app.get("/api/jobs/<job_id>")
def get_job(job_id: str):
    return jsonify(_job_view(job_id))


@app.get("/api/jobs/<job_id>/log")
def get_log(job_id: str):
    log_path = _job_dir(job_id) / "process.log"
    if not log_path.is_file():
        abort(404)
    with log_path.open("rb") as stream:
        stream.seek(0, os.SEEK_END)
        size = stream.tell()
        stream.seek(max(0, size - MAX_LOG_BYTES))
        log = stream.read().decode("utf-8", errors="replace")
    return jsonify(text=log, truncated=size > MAX_LOG_BYTES)


@app.get("/api/jobs/<job_id>/files/<filename>")
def get_file(job_id: str, filename: str):
    job_dir = _job_dir(job_id)
    if filename not in ARTIFACTS or not (job_dir / filename).is_file():
        abort(404)
    return send_from_directory(job_dir, filename, as_attachment=filename.endswith(".gcode"))


if __name__ == "__main__":
    JOBS_DIR.mkdir(parents=True, exist_ok=True)
    app.run(host="127.0.0.1", port=int(os.environ.get("WRITEAPI_PORT", "8080")),
            debug=False, threaded=True)
