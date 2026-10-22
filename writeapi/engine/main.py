"""书法笔迹提取程序 —— 主入口。

从黑白书法图片中提取原始笔迹信息（位置/压力/速度/时序/笔画分类），
调用多家视觉大模型 API，输出结构化 JSON 或 CSV。

示例：
    python main.py --image 书法作品.png --provider openai --output result.json
    python main.py --image 书法作品.png --provider zhipu --output result.json
    python main.py --image 书法作品.png --provider ollama --output result.json
"""

from __future__ import annotations

import argparse
import csv
import json
import logging
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

# 允许从项目根目录直接运行，也允许作为包导入
sys.path.insert(0, str(Path(__file__).resolve().parent))

from dotenv import load_dotenv  # noqa: E402

from core import hanzi_ref, visualizer  # noqa: E402
from core.image_processor import ImageProcessingError, load_image  # noqa: E402
from core.model_adapter import ModelAdapter, ModelAdapterError  # noqa: E402
from core.prompt_builder import (  # noqa: E402
    build_gt_first_system_prompt,
    build_gt_refine_system_prompt,
    build_gt_refine_user_prompt,
    build_ocr_system_prompt,
    build_ocr_user_prompt,
    build_refine_system_prompt,
    build_refine_user_prompt,
    build_system_prompt,
    build_user_prompt,
    list_styles,
)

logger = logging.getLogger("calligraphy")


# ---------------------------------------------------------------------------
# 日志
# ---------------------------------------------------------------------------
def setup_logging(verbose: bool = False) -> None:
    """配置控制台日志。"""
    level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )


# ---------------------------------------------------------------------------
# 命令行参数
# ---------------------------------------------------------------------------
def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    """解析命令行参数。"""
    parser = argparse.ArgumentParser(
        prog="main.py",
        description="从黑白书法图片中提取原始笔迹信息（调用多家视觉大模型 API）",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "示例:\n"
            "  python main.py --image 书法作品.png --provider openai\n"
            "  python main.py --image 书法作品.png --provider zhipu --output result.json\n"
            "  python main.py --image 书法作品.png --provider ollama --output result.json\n"
        ),
    )
    parser.add_argument(
        "--image", "-i", required=False,
        help="输入图片：本地路径、HTTP(S) URL 或 Base64 Data URI",
    )
    parser.add_argument(
        "--provider", "-p", default=None,
        help="模型供应商名称（如 openai/zhipu/moonshot/qwen/siliconflow/ollama/gemini/claude）",
    )
    parser.add_argument(
        "--config", "-c", default=None,
        help="配置文件路径（默认取项目目录下的 config.json）",
    )
    parser.add_argument(
        "--output", "-o", default=None,
        help="输出文件路径（默认 output/result.json；扩展名决定格式 json/csv）",
    )
    parser.add_argument(
        "--format", "-f", choices=["json", "csv"], default=None,
        help="输出格式（默认由 --output 扩展名推断，未指定则 json）",
    )
    parser.add_argument(
        "--model", "-m", default=None,
        help="临时覆盖配置中的模型名",
    )
    parser.add_argument(
        "--style", choices=list_styles(), default=None,
        help="书法风格提示词（kaishu=楷书，general=通用；默认取配置 request.style）",
    )
    parser.add_argument(
        "--rounds", "-n", type=int, default=None,
        help="模型调用次数（默认取配置 request.rounds）。1=仅首轮；>1 时后续轮次把渲染图与原图一起回传比对修正，最终输出最后一轮结果",
    )
    parser.add_argument(
        "--hanzi", default=None,
        help="显式指定要分析的字（用于从 hanzi_data 加载标准笔顺真值；不传则从首轮结果自动识别）",
    )
    parser.add_argument(
        "--temperature", type=float, default=None,
        help="临时覆盖采样温度（0-2，越低越稳定）",
    )
    parser.add_argument(
        "--max-tokens", type=int, default=None,
        help="临时覆盖最大输出 token 数",
    )
    parser.add_argument(
        "--max-size", type=int, default=None,
        help="临时覆盖图片最大边长（像素），超过则等比缩放",
    )
    parser.add_argument(
        "--list-providers", action="store_true",
        help="列出所有已配置的供应商后退出",
    )
    parser.add_argument(
        "--raw", action="store_true",
        help="将模型原始文本回复保存到 <output>.raw.txt（调试用）",
    )
    parser.add_argument(
        "--visualize", dest="visualize", action="store_true", default=True,
        help="自动生成笔迹渲染图（默认开启，与 --output 同目录同名 .png）",
    )
    parser.add_argument(
        "--no-visualize", dest="visualize", action="store_false",
        help="不生成渲染图",
    )
    parser.add_argument(
        "--vis-output", default=None,
        help="渲染图输出路径（默认与 --output 同目录同名 .png）",
    )
    parser.add_argument(
        "--verbose", "-v", action="store_true",
        help="输出 DEBUG 级别日志",
    )
    return parser.parse_args(argv)


# ---------------------------------------------------------------------------
# 配置加载
# ---------------------------------------------------------------------------
def project_root() -> Path:
    """返回项目根目录（main.py 所在目录）。"""
    return Path(__file__).resolve().parent


def load_config(path: Optional[str]) -> Dict[str, Any]:
    """加载 JSON 配置文件。"""
    config_path = Path(path) if path else project_root() / "config.json"
    if not config_path.is_file():
        raise FileNotFoundError(f"配置文件不存在：{config_path}")
    with config_path.open("r", encoding="utf-8") as fh:
        config = json.load(fh)
    if "providers" not in config:
        raise ValueError(f"配置文件 {config_path} 缺少 'providers' 字段。")
    return config


def load_env() -> None:
    """加载项目根目录的 .env 文件（若存在）。"""
    env_path = project_root() / ".env"
    if env_path.is_file():
        load_dotenv(env_path)
        logger.debug("已加载环境变量文件 %s", env_path)
    else:
        # 兜底：尝试当前工作目录
        load_dotenv()


# ---------------------------------------------------------------------------
# JSON 解析与校验
# ---------------------------------------------------------------------------
_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL)


def extract_json(text: str) -> Dict[str, Any]:
    """从模型输出中稳健地提取 JSON 对象。

    兼容模型把 JSON 包在 Markdown 代码块里、或在 JSON 前后夹杂文字的情况。
    """
    text = text.strip()
    # 去掉 Markdown 代码块标记
    fence = _FENCE_RE.search(text)
    if fence:
        text = fence.group(1).strip()
    # 截取第一个 { 到最后一个 }
    start = text.find("{")
    end = text.rfind("}")
    if start == -1 or end == -1 or end <= start:
        raise ValueError("模型输出中未找到 JSON 对象。")
    text = text[start : end + 1]
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"JSON 解析失败：{exc}") from exc


def validate_result(data: Dict[str, Any]) -> None:
    """对模型输出做最小化校验，缺关键字段时给出清晰提示。"""
    if "characters" not in data:
        raise ValueError("输出缺少 'characters' 字段。")
    if not isinstance(data["characters"], list):
        raise ValueError("'characters' 应为列表。")
    if "metadata" not in data:
        data["metadata"] = {}
    total = 0
    for char in data["characters"]:
        strokes = char.get("strokes", []) if isinstance(char, dict) else []
        total += len(strokes)
    data["metadata"]["total_strokes"] = total


def normalize_coordinates(data: Dict[str, Any]) -> Dict[str, Any]:
    """把每个关键点的 x/y/z/v 规范化到 [0,1] 并保留两位小数。

    视觉模型有时会把 x/y 直接输出成绝对像素坐标（0~图片宽/高），而不是
    要求的归一化 0-1。若只做钳制，这些坐标会被全部压成 1.0，导致重建图
    与 GCode 变成空白（所有点塌缩到同一角点）。这里先按图片尺寸把像素
    坐标重新归一化，再钳制到 [0,1]，从根本上避免「空白 BUG」。
    """

    def _num(v: Any) -> Optional[float]:
        try:
            return float(v)
        except (TypeError, ValueError):
            return None

    # 1) 收集所有 x / y，判断它们的量纲（归一化 0-1 还是绝对像素）
    xs: List[float] = []
    ys: List[float] = []
    for char in data.get("characters", []):
        if not isinstance(char, dict):
            continue
        for stroke in char.get("strokes", []):
            if not isinstance(stroke, dict):
                continue
            for pt in stroke.get("points", []):
                if not isinstance(pt, dict):
                    continue
                nx = _num(pt.get("x"))
                ny = _num(pt.get("y"))
                if nx is not None:
                    xs.append(nx)
                if ny is not None:
                    ys.append(ny)

    meta = data.get("metadata")
    meta = meta if isinstance(meta, dict) else {}
    w = _num(meta.get("image_width"))
    h = _num(meta.get("image_height"))

    def _scale(vals: List[float], dim: Optional[float]) -> Optional[float]:
        """返回把该轴坐标缩回 0-1 的除数；若已归一化则返回 None。

        阈值取 1.5：允许归一化坐标出现轻微越界（如 1.02）而不误判为像素坐标；
        真正的像素坐标（数十到数千）会远超 1.5，触发按图片尺寸重新归一化。
        """
        if not vals:
            return None
        if max(vals) <= 1.5:
            return None
        # 存在明显 >1.5 的值 → 绝对像素坐标；优先按图片尺寸，其次按最大值近似
        if dim and dim > 0:
            return dim
        return max(vals) or 1.0

    sx = _scale(xs, w)
    sy = _scale(ys, h)

    def _norm(v: Any, scale: Optional[float]) -> float:
        nv = _num(v)
        if nv is None:
            return 0.5
        if scale:
            nv = nv / scale
        return round(max(0.0, min(1.0, nv)), 2)

    # 2) 应用规范化：x/y 按量纲缩放，z/v 只做钳制
    for char in data.get("characters", []):
        if not isinstance(char, dict):
            continue
        for stroke in char.get("strokes", []):
            if not isinstance(stroke, dict):
                continue
            for pt in stroke.get("points", []):
                if not isinstance(pt, dict):
                    continue
                if "x" in pt:
                    pt["x"] = _norm(pt["x"], sx)
                if "y" in pt:
                    pt["y"] = _norm(pt["y"], sy)
                if "z" in pt:
                    pt["z"] = _norm(pt["z"], None)
                if "v" in pt:
                    pt["v"] = _norm(pt["v"], None)
    return data


def extract_character(text: str) -> Optional[str]:
    """从 OCR 输出中提取首个汉字。"""
    text = (text or "").strip().strip('"\'`「」『』()（）[]【】。，,、:： ')
    for ch in text:
        if "\u4e00" <= ch <= "\u9fff":
            return ch
    return text[0] if text else None


# ---------------------------------------------------------------------------
# 输出
# ---------------------------------------------------------------------------
def flatten_rows(data: Dict[str, Any]) -> List[Dict[str, Any]]:
    """把嵌套结构拍平为 CSV 行。"""
    rows: List[Dict[str, Any]] = []
    for ci, char in enumerate(data.get("characters", [])):
        char_name = char.get("character", "") if isinstance(char, dict) else ""
        strokes = char.get("strokes", []) if isinstance(char, dict) else []
        for si, stroke in enumerate(strokes):
            points = stroke.get("points", []) if isinstance(stroke, dict) else []
            for pi, point in enumerate(points):
                rows.append(
                    {
                        "character_index": ci,
                        "character": char_name,
                        "stroke_index": si,
                        "stroke_type": stroke.get("stroke_type", ""),
                        "order": stroke.get("order", si + 1),
                        "point_index": pi,
                        "x": point.get("x", ""),
                        "y": point.get("y", ""),
                        "z": point.get("z", ""),
                        "v": point.get("v", ""),
                    }
                )
    return rows


def write_output(data: Dict[str, Any], output_path: Path, fmt: str) -> None:
    """写出 JSON 或 CSV 结果。"""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    if fmt == "csv":
        rows = flatten_rows(data)
        fieldnames = [
            "character_index", "character", "stroke_index", "stroke_type",
            "order", "point_index", "x", "y", "z", "v",
        ]
        with output_path.open("w", encoding="utf-8-sig", newline="") as fh:
            writer = csv.DictWriter(fh, fieldnames=fieldnames)
            writer.writeheader()
            writer.writerows(rows)
        logger.info("CSV 结果已写入 %s（共 %d 行）", output_path, len(rows))
    else:
        with output_path.open("w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)
        logger.info("JSON 结果已写入 %s", output_path)


def resolve_format(output_arg: Optional[str], fmt_arg: Optional[str]) -> str:
    """确定输出格式：显式 --format 优先，否则看 --output 扩展名。"""
    if fmt_arg:
        return fmt_arg
    if output_arg and output_arg.lower().endswith(".csv"):
        return "csv"
    return "json"


def resolve_output_path(output_arg: Optional[str], fmt: str) -> Path:
    """确定输出路径，默认 output/result.<ext>。"""
    if output_arg:
        return Path(output_arg)
    ext = "csv" if fmt == "csv" else "json"
    return project_root() / "output" / f"result.{ext}"


def resolve_vis_path(output_path: Path) -> Path:
    """渲染图默认路径：与输出文件同目录同名，扩展名 .png。"""
    return output_path.with_suffix(".png")


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------
def main(argv: Optional[List[str]] = None) -> int:
    """程序入口，返回退出码。"""
    args = parse_args(argv)
    setup_logging(args.verbose)
    load_env()

    try:
        config = load_config(args.config)
        adapter = ModelAdapter.from_config(config)

        # --list-providers
        if args.list_providers:
            print("已配置的供应商：")
            default = config.get("default_provider", "")
            for name in adapter.list_providers():
                provider = adapter.providers[name]
                marker = "  (默认)" if name == default else ""
                print(f"  - {name:<14} {provider.model}{marker}")
            return 0

        # --image 校验
        if not args.image:
            print("错误：缺少 --image 参数。使用 --help 查看用法。", file=sys.stderr)
            return 2

        provider_name = args.provider or config.get("default_provider", "openai")
        fmt = resolve_format(args.output, args.format)
        output_path = resolve_output_path(args.output, fmt)

        # 1) 图片预处理
        logger.info("加载图片：%s", args.image[:80])
        max_size = args.max_size if args.max_size is not None else config.get("request", {}).get("max_image_size", 2048)
        image = load_image(args.image, max_size=max_size)
        logger.info("图片就绪：%dx%d，MIME=%s", image.width, image.height, image.mime_type)

        # 2) 构建 Prompt（按书法风格）
        style = args.style or config.get("request", {}).get("style", "kaishu")
        system_prompt = build_system_prompt(style)
        user_prompt = build_user_prompt(style)
        logger.info("使用书法风格提示词 [%s]", style)

        # 3) 多轮调用：先 OCR 识别汉字 → 加载标准笔顺真值 → 首轮带真值分析 → 后续轮次回传比对修正
        rounds = max(1, int(args.rounds if args.rounds is not None else config.get("request", {}).get("rounds", 1)))
        logger.info("使用供应商 [%s]，共 %d 轮调用（风格 [%s]）", provider_name, rounds, style)

        # 3.1) 识别汉字（显式 --hanzi 优先，否则 OCR 一次）
        gt_char: Optional[str] = args.hanzi
        if gt_char is None:
            try:
                ocr_text = adapter.analyze_image(
                    provider_name=provider_name,
                    images=[image.data_uri],
                    system_prompt=build_ocr_system_prompt(),
                    user_prompt=build_ocr_user_prompt(),
                    model_override=args.model,
                    temperature=0.0,
                    max_tokens=32,
                )
                gt_char = extract_character(ocr_text)
                logger.info("OCR 识别结果：%s", gt_char)
            except ModelAdapterError as exc:
                logger.warning("OCR 识别失败：%s，后续退化为自比对。", exc)

        # 3.2) 加载标准笔顺真值（若存在）
        gt_count: Optional[int] = None
        gt_uri: Optional[str] = None
        if gt_char:
            try:
                if hanzi_ref.has_hanzi(gt_char):
                    gt_count = hanzi_ref.get_stroke_count(gt_char)
                    gt_uri = hanzi_ref.render_gt_data_uri(gt_char)
                    logger.info("已加载「%s」标准笔顺真值：%d 画。", gt_char, gt_count)
                else:
                    logger.info("未找到「%s」的标准笔顺数据，退化为自比对。", gt_char)
            except (KeyError, ValueError) as exc:
                logger.warning("加载标准笔顺真值失败：%s，退化为自比对。", exc)

        # 3.3) 多轮调用
        result: Optional[Dict[str, Any]] = None
        for round_no in range(1, rounds + 1):
            if round_no == 1:
                images = [image.data_uri]
                # 首轮就带上「字名 + 标准笔画数」真值，避免第一轮严重漏画/多画
                if gt_count is not None and gt_char:
                    sys_prompt = build_gt_first_system_prompt(style, gt_char, gt_count)
                else:
                    sys_prompt = system_prompt
                usr_prompt = user_prompt
            else:
                # 把上一轮结果渲染成图，与原图一起回传让模型比对修正
                rendered_uri = visualizer.render_data_uri(result)
                if gt_uri is not None:
                    # 有标准笔顺真值时：原图 + 自己的渲染图 + 标准笔顺参考图
                    images = [image.data_uri, rendered_uri, gt_uri]
                    sys_prompt = build_gt_refine_system_prompt(style, gt_count or 0)
                    usr_prompt = build_gt_refine_user_prompt(style, gt_count or 0)
                else:
                    images = [image.data_uri, rendered_uri]
                    sys_prompt = build_refine_system_prompt(style)
                    usr_prompt = build_refine_user_prompt(style)

            logger.info("第 %d/%d 轮：调用模型（图片 %d 张）……", round_no, rounds, len(images))
            raw_text = adapter.analyze_image(
                provider_name=provider_name,
                images=images,
                system_prompt=sys_prompt,
                user_prompt=usr_prompt,
                model_override=args.model,
                temperature=args.temperature,
                max_tokens=args.max_tokens,
            )

            if args.raw:
                tag = "" if rounds == 1 else f".round{round_no}"
                raw_path = output_path.with_suffix(output_path.suffix + f"{tag}.raw.txt")
                raw_path.write_text(raw_text, encoding="utf-8")
                logger.info("第 %d 轮原始回复已保存到 %s", round_no, raw_path)

            result = extract_json(raw_text)
            meta = result.setdefault("metadata", {})
            meta.setdefault("image_width", image.width)
            meta.setdefault("image_height", image.height)
            meta.setdefault("analysis_confidence", meta.get("analysis_confidence", 0.0))
            validate_result(result)
            logger.info("第 %d/%d 轮完成：共识别 %s 个笔画。", round_no, rounds, result["metadata"].get("total_strokes", "?"))

        if result is None:
            raise ValueError("未获得任何分析结果。")

        # 4) 输出最终结果
        write_output(result, output_path, fmt)

        # 5) 自动生成渲染图（最终结果）
        if args.visualize:
            try:
                vis_path = Path(args.vis_output) if args.vis_output else resolve_vis_path(output_path)
                visualizer.visualize(result, vis_path)
                logger.info("渲染图已保存到 %s", vis_path)
            except (ValueError, OSError) as exc:
                logger.warning("自动生成渲染图失败：%s", exc)

        total = result.get("metadata", {}).get("total_strokes", "?")
        logger.info("分析完成：共 %d 轮，最终识别 %s 个笔画。", rounds, total)
        return 0

    except FileNotFoundError as exc:
        logger.error("%s", exc)
        return 1
    except (ImageProcessingError, ModelAdapterError, ValueError) as exc:
        logger.error("处理失败：%s", exc)
        return 1
    except KeyboardInterrupt:
        logger.warning("用户中断。")
        return 130
    except Exception as exc:  # 兜底，避免裸 traceback
        logger.exception("发生未预期错误：%s", exc)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
