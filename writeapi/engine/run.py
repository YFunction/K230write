# -*- coding: utf-8 -*-
"""一条指令跑通全流程：设计提示词 → 提取笔画 → 输出 GCode + 对比渲染图。

用法示例：
    # 楷书，自动用 DeepSeek 设计提示词
    python run.py --image output/寿.png --char 寿 --output output/寿

    # 草书（不注入楷书笔画数）
    python run.py --image output/福_草书.png --char 福 --script caoshu --output output/福_草书

    # 指定额外要求（喂给 DeepSeek 设计提示词）
    python run.py --image output/南.png --char 南 --prompt "南字上横短下横长，注意框内两点" --output output/南

    # 直接用现成提示词文件（跳过 DeepSeek 设计）
    python run.py --image output/福_草书.png --prompt output/prompt_caoshu_福.txt --output output/福_草书2

    # 输出弧形工作区 GCode（机械臂：r∈[230,380]mm、y≥0、x=0 对称）—— 这是默认
    python run.py --image output/寿.png --char 寿 --output output/寿_arc

    # 若要直角绘图区 GCode，显式切换
    python run.py --image output/寿.png --char 寿 --gcode cartesian --output output/寿_rect

    # 自定义弧形落点/旋转（默认 anchor 为空 = x=0 对称，底部贴内半径 230）
    python run.py --image output/寿.png --char 寿 --anchor 0,230 --rotation 0 --output output/寿_arc2

产出的四个文件（以 --output 为前缀）：
    <output>.json          笔迹结果
    <output>.gcode         最终 GCode（默认弧形工作区 r∈[230,380]mm、y≥0、x=0 对称）
    <output>_compare.png   原图 vs 重建 对比图
    <output>_prompt.txt    实际使用的分析提示词（可复用于 --prompt 文件）
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from pathlib import Path
from typing import Any, Optional

sys.path.insert(0, str(Path(__file__).resolve().parent))

from PIL import Image, ImageDraw, ImageFont  # noqa: E402

from core import hanzi_ref  # noqa: E402
from core.char_coords import char_to_actual, strokes_to_gcode, workspace_report  # noqa: E402
from core.gcode import GCodeParams, result_to_gcode  # noqa: E402
from core.image_processor import load_image  # noqa: E402
from core.keypoint_cache import cache_path, load_keypoints, save_keypoints  # noqa: E402
from core.model_adapter import ModelAdapter, ModelAdapterError  # noqa: E402
from core.prompt_builder import build_caoshu_system_prompt, build_kaishu_feng_system_prompt  # noqa: E402
from core.prompt_generator import generate_analysis_prompt  # noqa: E402
from core.visualizer import catmull_rom  # noqa: E402
from main import (  # noqa: E402
    extract_json,
    load_config,
    load_env,
    normalize_coordinates,
    setup_logging,
    validate_result,
)

logger = logging.getLogger("calligraphy.run")

SCRIPT_CHOICES = ("kaishu", "caoshu")
GCODE_CHOICES = ("cartesian", "arc")


# ---------------------------------------------------------------------------
# 小工具
# ---------------------------------------------------------------------------
def _first_cjk(text: str) -> str:
    """从字符串里取第一个汉字（用于从文件名推断字名）。"""
    for ch in text or "":
        if "\u4e00" <= ch <= "\u9fff":
            return ch
    return ""


def _font(size: int) -> ImageFont.ImageFont:
    for p in ("/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc", "C:/Windows/Fonts/simhei.ttf", "C:/Windows/Fonts/msyh.ttc", "C:/Windows/Fonts/simsun.ttc"):
        try:
            return ImageFont.truetype(p, size)
        except OSError:
            continue
    return ImageFont.load_default()


def render_recon(result: dict, size: int) -> Image.Image:
    """黑墨重建：线宽=压力 z（顿笔粗、出锋细），红数字=笔顺。"""
    img = Image.new("RGB", (size, size), (255, 255, 255))
    d = ImageDraw.Draw(img)
    f = _font(int(size * 0.045))
    pad = size * 0.04
    k = 0
    for c in result.get("characters", []):
        for s in c.get("strokes", []):
            k += 1
            pts = s["points"]
            xs = [pad + p["x"] * (size - 2 * pad) for p in pts]
            ys = [pad + p["y"] * (size - 2 * pad) for p in pts]
            zs = [p["z"] for p in pts]
            if len(pts) == 1:
                r = max(2, int(1 + zs[0] * 10))
                d.ellipse([xs[0] - r, ys[0] - r, xs[0] + r, ys[0] + r], fill=(20, 20, 20))
            else:
                dx, dy, dz = catmull_rom(xs, 10), catmull_rom(ys, 10), catmull_rom(zs, 10)
                for i in range(len(dx) - 1):
                    w = max(1, int(1 + dz[i] * 10))
                    d.line([(dx[i], dy[i]), (dx[i + 1], dy[i + 1])], fill=(20, 20, 20), width=w, joint="curve")
            d.text((xs[0] + 6, ys[0] - 16), str(k), fill=(210, 0, 0), font=f)
    return img


# ---------------------------------------------------------------------------
# 参数
# ---------------------------------------------------------------------------
def parse_args(argv: Optional[list] = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        prog="run.py",
        description="一条指令：设计提示词 → 提取笔画 → GCode + 对比图",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    p.add_argument("--image", "-i", required=True, help="输入书法图片路径（黑字白底）")
    p.add_argument("--char", "-c", default=None, help="字名（如 寿/福）；缺省时从图片文件名推断")
    p.add_argument("--prompt", "-p", default="",
                   help="你的提示词/需求：若为已存在的文件路径则直接用作分析提示词（跳过 DeepSeek 设计）；"
                        "否则作为核心需求交给 DeepSeek 理解并丰富成完整分析提示词")
    p.add_argument("--output", "-o", required=True,
                   help="输出前缀（不含扩展名）。产出 <out>.json/.gcode/_compare.png/_prompt.txt")
    p.add_argument("--script", "-s", choices=SCRIPT_CHOICES, default="kaishu",
                   help="书体（仅影响内置兜底提示词与分析文案；DeepSeek 设计走通用模板）：kaishu=楷书 | caoshu=草书")
    p.add_argument("--gcode", "-g", choices=GCODE_CHOICES, default="arc",
                   help="GCode 坐标系：arc=弧形工作区（默认）r∈[230,380]mm、y≥0、默认 x=0 对称 | cartesian=直角绘图区")
    p.add_argument("--provider", default="astra", help="视觉分析供应商（默认 astra）")
    p.add_argument("--model", default="gpt-6.1-sol", help="视觉分析模型（默认 gpt-6.1-sol）")
    p.add_argument("--prompt-provider", default="deepseek", help="设计提示词的供应商（默认 deepseek）")
    p.add_argument("--prompt-model", default=None, help="提示词模型名称；默认使用供应商配置")
    p.add_argument("--stroke-count", type=int, default=None, help="标准笔画数（楷书；缺省自动从 hanzi_data 查）")
    p.add_argument("--skip-design", action="store_true", help="跳过 DeepSeek，直接用内置提示词")
    p.add_argument("--prompt-literal", action="store_true", help="Treat --prompt as raw DeepSeek input")
    p.add_argument("--prompt-max-tokens", type=int, default=16000, help="设计提示词的最大输出 token（默认 16000）")
    p.add_argument("--analyze-retries", type=int, default=2,
                   help="分析输出不合规（缺 characters 等）时的额外重试次数（默认 2，即最多 3 次尝试）")
    # 直角 GCode 参数
    p.add_argument("--width", type=float, default=120.0, help="直角绘图区宽 mm（默认 120）")
    p.add_argument("--height", type=float, default=120.0, help="直角绘图区高 mm（默认 120）")
    # 弧形 GCode 参数
    p.add_argument("--size", type=float, default=100.0, help="弧形工作区字边长 mm（默认 100）")
    p.add_argument("--feed-depth", type=float, default=1.0, help="弧形落笔深度 mm（默认 1）")
    p.add_argument("--safe-height", type=float, default=10.0, help="弧形抬笔安全高度 mm（默认 10）")
    p.add_argument("--anchor", default=None,
                   help="弧形工作区字左下角基准点 (x,y) mm，如 '0,230'；缺省自动 x=0 对称（-size/2, 230）")
    p.add_argument("--rotation", type=float, default=0.0,
                   help="弧形工作区字旋转角度（度，绕左下角基准点，逆时针为正；默认 0）")
    p.add_argument("--step-mm", type=float, default=0.5,
                   help="弧形 GCode 目标小段长度 mm（C2 贝塞尔+均匀弧长重采样，默认 0.5；0=不插值）")
    p.add_argument("--config", default=None)
    p.add_argument("--verbose", "-v", action="store_true")
    return p.parse_args(argv)


# ---------------------------------------------------------------------------
# 各步骤
# ---------------------------------------------------------------------------
def design_prompt(args: argparse.Namespace, adapter: ModelAdapter, char: str, stroke_count: int) -> tuple[str, str]:
    """返回 (prompt, source)。source ∈ {deepseek, builtin, file}。"""
    # 1) 用户直接给了一个提示词文件 → 原样使用
    pfile = Path(args.prompt)
    if args.prompt and not args.prompt_literal and pfile.is_file():
        prompt = pfile.read_text(encoding="utf-8").strip()
        if not prompt:
            raise ValueError(f"提示词文件为空：{pfile}")
        logger.info("直接使用提示词文件：%s（%d 字）", pfile, len(prompt))
        return prompt, "file"

    # 2) 跳过设计 → 内置提示词
    if args.skip_design:
        if args.script == "caoshu":
            prompt = build_caoshu_system_prompt(char)
        else:
            prompt = build_kaishu_feng_system_prompt(char, stroke_count)
        logger.info("使用内置提示词（%s）。", args.script)
        return prompt, "builtin"

    # 3) DeepSeek 设计（把 --prompt 作为核心需求，丰富成完整提示词；失败回退内置）
    try:
        prompt = generate_analysis_prompt(
            adapter, args.prompt_provider,
            user_prompt=args.prompt, character=char,
            model_override=args.prompt_model,
            max_tokens=args.prompt_max_tokens,
        )
        logger.info("提示词由 [%s] 生成。", args.prompt_provider)
        return prompt, "deepseek"
    except Exception as exc:  # noqa: BLE001 —— 回退兜底，保证流程能跑完
        logger.warning("设计提示词失败：%s，改用内置提示词。", exc)
        if args.script == "caoshu":
            return build_caoshu_system_prompt(char), "builtin"
        return build_kaishu_feng_system_prompt(char, stroke_count), "builtin"


def analyze(
    args: argparse.Namespace,
    adapter: ModelAdapter,
    config: dict,
    prompt: str,
    char: str,
    out_base: Path,
    max_attempts: int,
) -> dict:
    prepared = load_image(args.image, max_size=config["request"].get("max_image_size", 2048))
    script_label = "草书" if args.script == "caoshu" else "楷书"
    base_user_prompt = (
        f"请分析这张黑白{script_label}书法图片，"
        "严格按 System Prompt 的 JSON 格式一次性输出完整笔迹信息。"
    )
    last_raw = ""
    for attempt in range(1, max_attempts + 1):
        user_prompt = base_user_prompt
        if attempt > 1:
            user_prompt += "（上一次输出不合规：顶层必须包含 characters 数组，请严格按 System Prompt 的 schema 输出完整 JSON。）"
        raw = adapter.analyze_image(
            provider_name=args.provider, images=[prepared.data_uri],
            system_prompt=prompt, user_prompt=user_prompt,
            model_override=args.model, temperature=0.0, max_tokens=8192,
        )
        last_raw = raw

        # JSON 解析失败（模型输出非 JSON / 被截断）
        try:
            result = extract_json(raw)
        except ValueError as exc:
            logger.warning("第 %d/%d 次分析：%s，重试……", attempt, max_attempts, exc)
            continue

        # 顶层缺少 characters 数组（模型可能返回了 error 对象或 schema 不符）
        if "characters" not in result or not isinstance(result.get("characters"), list):
            hint = ""
            for k in ("error", "message", "reason", "detail"):
                if k in result:
                    hint = f"（模型返回字段 {k}={result[k]!r}）"
                    break
            logger.warning("第 %d/%d 次分析：输出缺少 characters 字段%s，重试……", attempt, max_attempts, hint)
            continue

        # 成功
        result.setdefault("metadata", {}).update({
            "image_width": prepared.width, "image_height": prepared.height,
            "style": script_label,
        })
        if char:
            result["metadata"]["char"] = char
            for c in result.get("characters", []):
                if isinstance(c, dict) and not c.get("char"):
                    c["char"] = char
        validate_result(result)
        normalize_coordinates(result)
        return result

    # 全部尝试失败：保存原始输出供排查
    raw_path = out_base.with_name(out_base.name + "_raw.txt")
    raw_path.write_text(last_raw, encoding="utf-8")
    raise ValueError(
        f"视觉模型连续 {max_attempts} 次未输出合法的 characters 结构。"
        f"原始输出已保存到 {raw_path}，请检查模型实际返回内容"
        "（常见原因：模型返回了 error 对象、schema 不符、或输出被截断）。"
        "可换 --model / --provider，或检查 --char 与图片是否一致后重试。"
    )


def build_gcode(args: argparse.Namespace, result: dict) -> str:
    if args.gcode == "arc":
        char_data = result["characters"][0]
        # 解析 --anchor（默认 None → char_to_actual 自动 x=0 对称、底部贴内半径 230）
        anchor = None
        if args.anchor:
            parts = [v.strip() for v in str(args.anchor).split(",")]
            if len(parts) == 2:
                try:
                    anchor = (float(parts[0]), float(parts[1]))
                except ValueError:
                    logger.warning("--anchor 解析失败（%r），采用默认 x=0 对称。", args.anchor)
                    anchor = None
            else:
                logger.warning("--anchor 应为 'x,y'（%r），采用默认 x=0 对称。", args.anchor)
        strokes = char_to_actual(
            char_data, anchor=anchor, size=args.size, rotation_deg=args.rotation,
            feed_depth=args.feed_depth, safe_height=args.safe_height, pressure_scale=0.0,
        )
        gcode = strokes_to_gcode(strokes, safe_height=args.safe_height, step_mm=args.step_mm)
        inside, outside = workspace_report(strokes)
        logger.info(
            "弧形工作空间（r∈[230,380]mm、y≥0）：%d 点在范围内，%d 点越界%s。",
            inside, outside,
            "（默认 x=0 对称）" if anchor is None else f"（anchor={anchor}）",
        )
        return gcode
    params = GCodeParams(width=args.width, height=args.height)
    return result_to_gcode(result, params)


def render_compare(args: argparse.Namespace, result: dict, char: str, out_base: Path) -> None:
    panel, label, gap = 420, 40, 6
    canvas = Image.new("RGB", (2 * panel + gap, panel + label), (240, 240, 240))
    d = ImageDraw.Draw(canvas)
    f = _font(16)
    orig = Image.open(args.image).convert("L").resize((panel, panel), Image.Resampling.LANCZOS)
    d.text((4, 4), f"原图「{char or '?'}」", fill=(30, 30, 30), font=f)
    canvas.paste(orig.convert("RGB"), (0, label))
    recon = render_recon(result, panel)
    types = [s.get("stroke_type", "") for s in result["characters"][0]["strokes"]]
    d.text((panel + gap + 4, 4), f"{args.model} 重建（{len(types)} 单元）", fill=(30, 30, 30), font=f)
    canvas.paste(recon, (panel + gap, label))
    canvas.save(out_base.with_name(out_base.name + "_compare.png"))


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------
def analysis_cache(args: argparse.Namespace, config: dict, char: str, stroke_count: int | None):
    return cache_path(
        Path(args.image), char=char, script=args.script, provider=args.provider,
        model=args.model, prompt=args.prompt, prompt_literal=args.prompt_literal,
        prompt_provider=args.prompt_provider,
        prompt_max_tokens=args.prompt_max_tokens, skip_design=args.skip_design,
        stroke_count=stroke_count, config=config,
    )


def main(argv: Optional[list] = None) -> int:
    args = parse_args(argv)
    setup_logging(args.verbose)
    load_env()

    try:
        config = load_config(args.config)
        adapter = ModelAdapter.from_config(config)

        # 字名：显式 > 文件名推断
        char = args.char or _first_cjk(Path(args.image).stem)

        # 楷书笔画数（草书不需要、也不应注入）
        stroke_count = args.stroke_count
        if args.script == "kaishu" and stroke_count is None:
            try:
                stroke_count = hanzi_ref.get_stroke_count(char) if char else 0
            except KeyError:
                logger.warning("hanzi_data 中无「%s」真值，笔画数记为 0（提示词将只给字名）。", char)
                stroke_count = 0
        elif args.script == "caoshu":
            stroke_count = 0

        out_base = Path(args.output)
        out_base.parent.mkdir(parents=True, exist_ok=True)

        cache_file, image_hash = analysis_cache(args, config, char, stroke_count)
        cached_characters = load_keypoints(cache_file)
        prompt_path = out_base.with_name(out_base.name + "_prompt.txt")
        if cached_characters is None:
            provider = adapter.get_provider(args.provider)
            if (provider.api_key_env and not provider.api_key
                    and not os.environ.get(provider.api_key_env, "").strip()):
                raise ModelAdapterError(f"请设置环境变量 {provider.api_key_env} 后再分析未缓存的图片。")
            # 1) 设计提示词；2) 用视觉模型提取并规范化关键点
            prompt, source = design_prompt(args, adapter, char, stroke_count)
            prompt_path.write_text(prompt, encoding="utf-8")
            logger.info("用 [%s/%s] 分析图片：%s", args.provider, args.model, args.image)
            max_attempts = max(1, args.analyze_retries + 1)
            result = analyze(args, adapter, config, prompt, char, out_base, max_attempts)
            result["metadata"]["prompt_source"] = source
            try:
                save_keypoints(cache_file, result)
                logger.info("已缓存关键点：图像 SHA-256=%s，路径=%s", image_hash, cache_file)
            except (OSError, ValueError) as exc:
                logger.warning("关键点缓存未保存：%s", exc)
        else:
            with Image.open(args.image) as source_image:
                image_width, image_height = source_image.size
            result = {
                "metadata": {
                    "image_width": image_width, "image_height": image_height,
                    "style": "草书" if args.script == "caoshu" else "楷书",
                    "prompt_source": "cache", "cache_hit": True,
                    "model": f"{args.provider}/{args.model}",
                },
                "characters": cached_characters,
            }
            validate_result(result)
            source = "cache"
            prompt_path.write_text("本次使用图像哈希对应的缓存关键点，未调用模型。\n", encoding="utf-8")
            logger.info("关键点缓存命中：图像 SHA-256=%s，跳过提示词设计和视觉识别。", image_hash)
        if char:
            result["metadata"]["char"] = char
        result["metadata"]["source_image_sha256"] = image_hash
        json_path = out_base.with_suffix(".json")
        json_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")

        # 3) GCode
        gcode = build_gcode(args, result)
        gcode_path = out_base.with_suffix(".gcode")
        gcode_path.write_text(gcode, encoding="utf-8")

        # 4) 对比渲染图
        render_compare(args, result, char, out_base)

        types = [s.get("stroke_type", "") for s in result["characters"][0]["strokes"]]
        conf = result.get("metadata", {}).get("analysis_confidence", "?")
        print(f"完成「{char or '?'}」：{len(types)} 个笔画单元，置信度 {conf}")
        print("  ".join(types))
        print("JSON    :", json_path)
        print("GCode   :", gcode_path, f"（{args.gcode}）")
        print("对比图  :", out_base.with_name(out_base.name + "_compare.png"))
        print("提示词  :", prompt_path, f"（来源：{source}）")
        return 0

    except FileNotFoundError as exc:
        logger.error("%s", exc)
        return 1
    except (ModelAdapterError, ValueError, KeyError) as exc:
        logger.error("处理失败：%s", exc)
        return 1
    except KeyboardInterrupt:
        logger.warning("用户中断。")
        return 130
    except Exception as exc:  # noqa: BLE001
        logger.exception("发生未预期错误：%s", exc)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
