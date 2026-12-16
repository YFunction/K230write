"""Generate five idioms and five couplets through DeepSeek -> Astra.

Usage (after filling engine/.env, with Python 3.12 and requirements installed):
    python generate_vision_collection.py
    python generate_vision_collection.py --only 1 --workers 1

All character paths come from analysis of locally rendered images. This script
does not load the project's character stroke reference data. Existing model
responses are reused, so an interrupted batch can be resumed safely.
"""

from __future__ import annotations

import argparse
import base64
import json
import math
import re
import sys
import threading
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
VENDOR = ROOT / "vendor"
if VENDOR.is_dir():
    sys.path.insert(0, str(VENDOR))

from PIL import Image, ImageDraw, ImageFont
from dotenv import load_dotenv

ENGINE = ROOT / "engine"
sys.path.insert(0, str(ENGINE))

from core.char_coords import (  # noqa: E402
    _smooth_points, char_to_actual, check_workspace, strokes_to_gcode,
)
from core.model_adapter import ModelAdapter  # noqa: E402
from core.prompt_generator import generate_analysis_prompt  # noqa: E402

WORKS = (
    ("idiom", "春暖花开", None),
    ("idiom", "山清水秀", None),
    ("idiom", "风和日丽", None),
    ("idiom", "厚德载物", None),
    ("idiom", "宁静致远", None),
    ("couplet", "春风迎新岁", "瑞雪兆丰年"),
    ("couplet", "天增岁月人增寿", "春满乾坤福满门"),
    ("couplet", "一帆风顺年年好", "万事如意步步高"),
    ("couplet", "山清水秀风光好", "人寿年丰喜事多"),
    ("couplet", "书山有路勤为径", "学海无涯苦作舟"),
)

FONT = ROOT / "fonts" / "DuanNingCaoShu-2.ttf"
CELL_PX = 275
IMAGE_H = 360
STEP_MM = .5
MODEL_ID = "gpt-6-astra"
DEFAULT_VISION_PROVIDER = "astra"
DEFAULT_PROMPT_PROVIDER = "deepseek"
LOG_PATH: Path | None = None
LOG_LOCK = threading.Lock()


def report(message: str) -> None:
    line = f"[{datetime.now().strftime('%H:%M:%S')}] {message}"
    with LOG_LOCK:
        print(line, flush=True)
        if LOG_PATH is not None:
            with LOG_PATH.open("a", encoding="utf-8") as stream:
                stream.write(line + "\n")


def render_text(text: str, path: Path) -> None:
    """Use the same brush font and per-character geometry as showcase.py."""
    width = len(text) * CELL_PX + 20
    image = Image.new("RGB", (width, IMAGE_H), (249, 245, 235))
    draw = ImageDraw.Draw(image)
    draw.rectangle((18, 18, width - 18, IMAGE_H - 18), outline=(213, 203, 187), width=2)
    font = ImageFont.truetype(str(FONT), 220)
    for index, char in enumerate(text):
        draw.text((146 + index * CELL_PX, 179), char,
                  font=font, anchor="mm", fill=(39, 45, 40))
    image.save(path)


def prompt_for(text: str) -> str:
    names = "、".join(text)
    return (
        "你是书法笔迹分析专家。只观察所给图片，从左到右分析文字「" + text + "」。"
        "请返回恰好 " + str(len(text)) + " 个 characters，字符依次为 " + names + "。"
        "每个 characters 元素有 character、strokes；每个笔画有 stroke_type、order、points。"
        "把可见的笔画中心线表示为 2 到 8 个有序关键点；相连的笔画可作一个轨迹单元。"
        "每点包含 x、y、z、v，均为 0 到 1 的数字。x/y 以整张图片的左上角为原点，"
        "分别按整张图片的宽和高归一化；z 是估计的压力，v 是估计的速度。"
        "只输出一个合法 JSON 对象，顶层为 characters 数组和 metadata 对象。"
        "不要使用任何外部笔画数据库或预设轨迹，不要补画图中看不到的笔画。"
    )


def parse_model_json(raw: str) -> dict:
    raw = raw.strip()
    if raw.startswith("```"):
        raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw)
    start, end = raw.find("{"), raw.rfind("}")
    if start < 0 or end < start:
        raise ValueError("模型回复没有 JSON 对象")
    return json.loads(raw[start:end + 1])


def validate_response(data: dict, text: str) -> None:
    characters = data.get("characters")
    if not isinstance(characters, list) or len(characters) != len(text):
        raise ValueError(f"模型返回的字数不是 {len(text)}")
    for expected, char in zip(text, characters):
        if not isinstance(char, dict) or char.get("character") != expected:
            raise ValueError(f"模型未按预期识别「{expected}」")
        strokes = char.get("strokes")
        if not isinstance(strokes, list) or not strokes:
            raise ValueError(f"「{expected}」缺少笔画")
        for stroke in strokes:
            points = stroke.get("points")
            if not isinstance(points, list) or len(points) < 2:
                raise ValueError(f"「{expected}」存在空笔画")
            for point in points:
                if any(not math.isfinite(float(point[k])) for k in ("x", "y", "z", "v")):
                    raise ValueError(f"「{expected}」的坐标无效")


def model_line(text: str, path: Path, result_path: Path, config: dict) -> dict:
    selection = config.get("generation", {})
    vision_provider = selection.get("vision_provider", DEFAULT_VISION_PROVIDER)
    model = selection.get("vision_model", MODEL_ID)
    prompt_provider = selection.get("prompt_provider", DEFAULT_PROMPT_PROVIDER)
    prompt_model = selection.get("prompt_model")
    design_provider = vision_provider if prompt_provider == "same" else prompt_provider
    pipeline = f"{prompt_provider}->{vision_provider}"
    if result_path.is_file():
        saved = json.loads(result_path.read_text(encoding="utf-8"))
        if (saved.get("metadata", {}).get("pipeline") == pipeline and
                saved.get("metadata", {}).get("model") == model and
                saved.get("metadata", {}).get("prompt_model") == prompt_model):
            validate_response(saved, text)
            report(f"复用已保存的 {pipeline} 结果：{text}")
            return saved
    render_text(text, path)
    requirements = prompt_for(text)
    requirements_path = result_path.with_name(result_path.stem + "_requirements.txt")
    requirements_path.write_text(requirements, encoding="utf-8")
    deepseek_path = result_path.with_name(result_path.stem + "_deepseek.txt")
    prompt_path = result_path.with_name(result_path.stem + "_prompt.txt")
    adapter = ModelAdapter.from_config(config)
    if prompt_provider == "builtin":
        designed_prompt = ""
        report(f"使用内置多字分析要求：{text}")
    elif deepseek_path.is_file() and deepseek_path.read_text(encoding="utf-8").strip():
        designed_prompt = deepseek_path.read_text(encoding="utf-8").strip()
        report(f"复用已保存的 {design_provider} 提示词：{text}")
    else:
        report(f"请求 {design_provider} 设计提示词：{text}")
        deepseek_finished = threading.Event()
        def waiting_deepseek() -> None:
            while not deepseek_finished.wait(30):
                report(f"仍在等待 DeepSeek：{text}")
        threading.Thread(target=waiting_deepseek, daemon=True).start()
        try:
            designed_prompt = generate_analysis_prompt(
                adapter, design_provider, user_prompt=requirements, character=text,
                model_override=model if prompt_provider == "same" else prompt_model,
                temperature=0.0, max_tokens=16000,
            )
        finally:
            deepseek_finished.set()
        deepseek_path.write_text(designed_prompt, encoding="utf-8")
        report(f"{design_provider} 提示词已保存：{deepseek_path}")
    # The generator's general schema sometimes says 'char'; our multi-character
    # result contract uses 'character'. Keep the exact input geometry explicit.
    prompt = (designed_prompt + "\n\n【本次图片的硬性要求】\n" + requirements
              if designed_prompt else requirements)
    prompt_path.write_text(prompt, encoding="utf-8")
    image_uri = "data:image/png;base64," + base64.b64encode(path.read_bytes()).decode("ascii")
    report(f"请求 {vision_provider} ({model})：{text}")
    finished = threading.Event()
    def waiting() -> None:
        while not finished.wait(30):
            report(f"仍在等待 Astra：{text}")
    threading.Thread(target=waiting, daemon=True).start()
    try:
        raw = adapter.analyze_image(
            provider_name=vision_provider, images=[image_uri],
            system_prompt=prompt,
            user_prompt="请按所述 JSON 结构分析这张书法图片。",
            model_override=model, temperature=0.0, max_tokens=16000,
        )
    finally:
        finished.set()
    result_path.with_name(result_path.stem + "_raw.txt").write_text(raw, encoding="utf-8")
    report(f"收到 {vision_provider} 回复，正在校验：{text}")
    data = parse_model_json(raw)
    validate_response(data, text)
    data.setdefault("metadata", {}).update({"pipeline": pipeline, "model": model,
                                              "vision_provider": vision_provider,
                                              "prompt_provider": prompt_provider,
                                              "prompt_model": prompt_model})
    result_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    report(f"识别结果已保存：{result_path}")
    return data


def model_chars(text: str, folder: Path, stem: str, config: dict) -> list[dict]:
    path = folder / f"source_{stem}.png"
    result_path = folder / f"vision_{stem}.json"
    try:
        data = model_line(text, path, result_path, config)
        return local_characters(data, text)
    except ValueError:
        if len(text) <= 1:
            raise
        split = len(text) // 2
        report(f"识别结果不完整，拆分「{text}」重试")
        return (model_chars(text[:split], folder, stem + "a", config) +
                model_chars(text[split:], folder, stem + "b", config))


def local_characters(data: dict, text: str) -> list[dict]:
    width = len(text) * CELL_PX + 20
    output = []
    for index, source in enumerate(data["characters"]):
        left = 146 + index * CELL_PX - CELL_PX / 2
        top = 179 - CELL_PX / 2
        strokes = []
        for order, stroke in enumerate(source["strokes"], 1):
            points = []
            for point in stroke["points"]:
                x = (float(point["x"]) * width - left) / CELL_PX
                y = (float(point["y"]) * IMAGE_H - top) / CELL_PX
                if not (-.15 <= x <= 1.15 and -.15 <= y <= 1.15):
                    raise ValueError(f"「{text[index]}」的识别点落在相邻字格")
                points.append({
                    "x": round(max(0., min(1., x)), 5),
                    "y": round(max(0., min(1., y)), 5),
                    "z": round(max(0., min(1., float(point["z"]))), 3),
                    "v": round(max(0., min(1., float(point["v"]))), 3),
                })
            strokes.append({"stroke_type": str(stroke.get("stroke_type", "图像笔画")),
                            "order": order, "points": points})
        output.append({"character": text[index], "strokes": strokes})
    return output


def placements(kind: str, upper: str, lower: str | None):
    if kind == "idiom":
        cell, gap = 24., 5.
        width = len(upper) * cell + (len(upper) - 1) * gap
        return [(-width / 2 + i * (cell + gap), 265., cell, "horizontal")
                for i in range(len(upper))]
    assert lower is not None and len(upper) == len(lower)
    n = len(upper)
    cell, gap = (19., 4.) if n == 5 else (14., 3.)
    bottom = 247.
    return ([(10., bottom + (n - 1 - i) * (cell + gap), cell, "upper_right")
             for i in range(n)] +
            [(-10. - cell, bottom + (n - 1 - i) * (cell + gap), cell, "lower_left")
             for i in range(n)])


def render_path(strokes: list[dict], path: Path) -> None:
    width, height, scale = 900, 520, 4.
    image = Image.new("RGB", (width, height), "#faf8f2")
    draw = ImageDraw.Draw(image)
    for stroke in strokes:
        points = [(width / 2 + p[0] * scale, height - 35 - (p[1] - 225) * scale)
                  for p in stroke["points"]]
        if len(points) > 1:
            draw.line(points, fill="#243e36", width=2, joint="curve")
    image.save(path)


def generate_work(index: int, work: tuple, output: Path, config: dict) -> dict:
    kind, upper, lower = work
    folder = output / f"{index:02d}_{upper}"
    folder.mkdir(parents=True, exist_ok=True)
    report(f"开始 {index:02d} {upper}{'／' + lower if lower else ''}")
    chars = model_chars(upper, folder, "upper", config)
    if lower:
        chars += model_chars(lower, folder, "lower", config)
    if len(chars) != len(upper) + len(lower or ""):
        raise ValueError("最终字数不正确")
    title = upper if lower is None else f"{upper}／{lower}"
    smooth_chars, gcode_strokes = [], []
    for char, (x, y, cell, role) in zip(chars, placements(kind, upper, lower)):
        actual = char_to_actual(char, anchor=(x, y), size=cell)
        smooth = []
        for stroke in actual:
            points = _smooth_points(stroke["points"], STEP_MM)
            if any(not check_workspace(px, py) for px, py, _, _ in points):
                raise ValueError(f"{title} 的轨迹超出工作区")
            smooth.append({**stroke, "points": points})
            gcode_strokes.append({**stroke, "points": points,
                                  "order": len(gcode_strokes) + 1,
                                  "stroke_type": f"{char['character']} {stroke['stroke_type']}"})
        smooth_chars.append({"character": char["character"], "role": role,
                             "anchor_mm": [x, y], "cell_mm": cell, "strokes": smooth})
    selection = config.get("generation", {})
    vision_provider = selection.get("vision_provider", DEFAULT_VISION_PROVIDER)
    model = selection.get("vision_model", MODEL_ID)
    prompt_provider = selection.get("prompt_provider", DEFAULT_PROMPT_PROVIDER)
    result = {"metadata": {"title": title, "kind": kind,
                           "source": f"rendered image -> {prompt_provider} prompt -> {vision_provider} vision",
                           "prompt_source": prompt_provider,
                           "model": f"{vision_provider}/{model}",
                           "total_strokes": len(gcode_strokes)},
              "characters": chars}
    trajectory = {"title": title, "units": "mm", "coordinate_system": "arc",
                  "step_mm": STEP_MM, "characters": smooth_chars}
    (folder / "result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    (folder / "trajectory.json").write_text(json.dumps(trajectory, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    (folder / "result.gcode").write_text(strokes_to_gcode(gcode_strokes, step_mm=0, return_home=False), encoding="utf-8")
    render_path(gcode_strokes, folder / "preview.png")
    points = [p for s in gcode_strokes for p in s["points"]]
    record = {"index": index, "kind": kind, "title": title, "folder": folder.name,
              "characters": len(chars), "strokes": len(gcode_strokes),
              "trajectory_points": len(points),
              "radius_mm": [round(min(math.hypot(p[0], p[1]) for p in points), 3),
                            round(max(math.hypot(p[0], p[1]) for p in points), 3)]}
    report(f"完成 {index:02d} {title}: {record['strokes']} 段 / {record['trajectory_points']} 点；预览 {folder / 'preview.png'}")
    return record


def main() -> int:
    global LOG_PATH
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT.parent / "output" / "calligraphy_10_deepseek_astra")
    parser.add_argument("--only", type=int, choices=range(1, 11))
    parser.add_argument("--text", help="生成一段自定义汉字（1 至 8 字）")
    parser.add_argument("--vision-provider", default=DEFAULT_VISION_PROVIDER)
    parser.add_argument("--vision-model", default=MODEL_ID)
    parser.add_argument("--prompt-provider", default=DEFAULT_PROMPT_PROVIDER,
                        help="builtin、same 或配置中的文字模型服务商")
    parser.add_argument("--prompt-model", default="")
    parser.add_argument("--workers", type=int, default=1)
    parser.add_argument("--retries", type=int, default=0,
                        help="API 请求失败后的重试次数；默认 0，避免上游持续报错时重复请求")
    args = parser.parse_args()
    if args.text is not None and (not 1 <= len(args.text) <= 8 or
                                  any(not "\u4e00" <= char <= "\u9fff" for char in args.text)):
        parser.error("--text must contain 1 to 8 Chinese characters")
    if args.text is not None and args.only is not None:
        parser.error("--text and --only cannot be combined")
    if not 1 <= args.workers <= 4:
        parser.error("--workers must be between 1 and 4")
    if not 0 <= args.retries <= 3:
        parser.error("--retries must be between 0 and 3")
    load_dotenv(ENGINE / ".env")
    config = json.loads((ENGINE / "config.json").read_text(encoding="utf-8"))
    config.setdefault("request", {})["max_retries"] = args.retries
    providers = config.get("providers", {})
    if args.vision_provider not in providers or not providers[args.vision_provider].get("supports_vision"):
        parser.error("--vision-provider is not a configured vision provider")
    if (args.prompt_provider not in {"builtin", "same"} and
            args.prompt_provider not in providers):
        parser.error("--prompt-provider is not configured")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/+\-]{0,127}", args.vision_model):
        parser.error("--vision-model has invalid characters")
    if args.prompt_model and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/+\-]{0,127}", args.prompt_model):
        parser.error("--prompt-model has invalid characters")
    config["generation"] = {"vision_provider": args.vision_provider,
                            "vision_model": args.vision_model,
                            "prompt_provider": args.prompt_provider,
                            "prompt_model": args.prompt_model or None}
    args.output.mkdir(parents=True, exist_ok=True)
    LOG_PATH = args.output / "progress.log"
    report(f"输出目录：{args.output}；视觉模型：{args.vision_provider}/{args.vision_model}；"
           f"提示词：{args.prompt_provider}；并发：{args.workers}；重试：{args.retries}")
    selected = ([(1, ("idiom", args.text, None))] if args.text is not None else
                [(i, work) for i, work in enumerate(WORKS, 1) if args.only is None or i == args.only])
    records = []
    # Only queue work as capacity becomes available. A failed task must not
    # start the remaining eight requests merely because they were pre-submitted.
    remaining = iter(selected)
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futures = {}

        def submit_next() -> None:
            try:
                index, work = next(remaining)
            except StopIteration:
                return
            futures[pool.submit(generate_work, index, work, args.output, config)] = index

        for _ in range(args.workers):
            submit_next()
        while futures:
            done, _ = wait(futures, return_when=FIRST_COMPLETED)
            for future in done:
                index = futures.pop(future)
                try:
                    records.append(future.result())
                except Exception as exc:
                    report(f"失败 {index:02d}：{exc}")
                    for pending in futures:
                        pending.cancel()
                    raise
            for _ in done:
                submit_next()
    manifest_path = args.output / "manifest.json"
    previous = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.is_file() else []
    by_index = {r["index"]: r for r in previous}
    by_index.update({r["index"]: r for r in records})
    manifest_path.write_text(json.dumps([by_index[i] for i in sorted(by_index)], ensure_ascii=False, indent=2), encoding="utf-8")
    (args.output / "README.md").write_text(
        "# 图像识别生成的成语与对联轨迹\n\n"
        "运行 `writeapi/generate_vision_collection.py` 可继续未完成的任务。"
        "每组包含源图片、视觉模型结果、归一化关键点、平滑后的实际坐标轨迹、GCode 和预览图。"
        "对联为上联右列、下联左列。每次先用 DeepSeek 设计并保存 System Prompt，"
        "再调用 writeapi 的 Astra 视觉模型，"
        "没有读取项目的汉字笔画参考数据。z/v 是模型对字体图片的估计，并非真实书写测量。"
        "GCode 未发送机械臂，实机使用前须校准零点与笔高。\n",
        encoding="utf-8",
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
