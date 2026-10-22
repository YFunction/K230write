"""书法描摹 Agent 的工具调用循环。

把「系统提示 + 原图 + 工具」发给具备 function calling 的视觉模型，
模型通过工具逐步重建笔画；本模块负责：
- 执行模型返回的 tool_calls（操作 TracingCanvas）
- 把每个工具结果（含实时渲染截图）回传
- 步骤上限 / 调用统计 / 每步截图落盘（便于复盘）
- 最终调用 finish 并组装结果
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, Dict, List, Optional

from core.agent_tools import TracingCanvas, image_to_data_uri
from core.model_adapter import ModelAdapter

logger = logging.getLogger(__name__)


def execute_tool_call(
    canvas: TracingCanvas,
    tool_call: Dict[str, Any],
    steps_dir: Optional[Path] = None,
    step: int = 0,
) -> Dict[str, Any]:
    """执行单个工具调用，返回 {"text": str, "image_uri": Optional[str]}。"""
    fn = tool_call.get("function", {})
    name = fn.get("name", "")
    try:
        args = json.loads(fn.get("arguments") or "{}")
    except json.JSONDecodeError:
        args = {}

    def _shot(prefix: str) -> Optional[str]:
        img = canvas.render_feedback()
        uri = image_to_data_uri(img)
        if steps_dir:
            steps_dir.mkdir(parents=True, exist_ok=True)
            img.save(steps_dir / f"step{step:03d}_{prefix}.png")
        return uri

    if name == "start_stroke":
        info = canvas.start_stroke(args.get("hint_type", ""))
        return {"text": json.dumps(
            {"status": "ok", **info, "message": "已开新笔画，请用 add_points 一次性给全整笔关键点"},
            ensure_ascii=False)}

    if name == "add_points":
        pts = args.get("points")
        if not isinstance(pts, list):
            return {"text": json.dumps({"status": "error", "message": "points 必须是数组"}, ensure_ascii=False)}
        try:
            info = canvas.add_points(pts)
        except ValueError as exc:
            return {"text": json.dumps({"status": "error", "message": str(exc)}, ensure_ascii=False)}
        uri = _shot("add")
        return {"text": json.dumps(
            {"status": "ok", **info, "message": "已加点并渲染，请看右边重建对照原图"},
            ensure_ascii=False), "image_uri": uri}

    if name == "render":
        uri = _shot("render")
        return {"text": json.dumps({"status": "ok", "message": "当前重建截图如下"}, ensure_ascii=False), "image_uri": uri}

    if name == "end_stroke":
        try:
            info = canvas.end_stroke(args.get("stroke_type", ""), args.get("confidence", 0.0))
        except ValueError as exc:
            return {"text": json.dumps({"status": "error", "message": str(exc)}, ensure_ascii=False)}
        return {"text": json.dumps(
            {"status": "ok", **info, "message": "本笔已结束，可开下一笔或 finish"},
            ensure_ascii=False)}

    if name == "finish":
        result = canvas.finish()
        return {"text": json.dumps(
            {"status": "finished", "reason": args.get("reason", ""), "total_strokes": result["metadata"]["total_strokes"]},
            ensure_ascii=False)}

    return {"text": json.dumps({"status": "error", "message": f"未知工具 {name}"}, ensure_ascii=False)}


def run_trace_agent(
    adapter: ModelAdapter,
    provider_name: str,
    original_image,
    canvas: TracingCanvas,
    system_prompt: str,
    user_prompt: str,
    tools: List[Dict[str, Any]],
    model_override: Optional[str] = None,
    temperature: Optional[float] = None,
    max_tokens: Optional[int] = None,
    max_steps: int = 40,
    steps_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """运行工具调用循环，返回最终结果 dict。"""
    original_uri = image_to_data_uri(original_image.convert("RGB"))
    messages: List[Dict[str, Any]] = [
        {"role": "system", "content": system_prompt},
        {
            "role": "user",
            "content": [
                {"type": "text", "text": user_prompt},
                {"type": "image_url", "image_url": {"url": original_uri}},
            ],
        },
    ]

    tool_calls_total = 0
    step = 0
    for step in range(1, max_steps + 1):
        message = adapter.chat(
            provider_name=provider_name,
            messages=messages,
            tools=tools,
            model_override=model_override,
            temperature=temperature,
            max_tokens=max_tokens,
        )
        if message.get("content") is None:
            message["content"] = ""
        messages.append(message)

        tool_calls = message.get("tool_calls") or []
        if not tool_calls:
            logger.info("第 %d 步：模型未再调用工具，结束循环。", step)
            break

        for tc in tool_calls:
            tool_calls_total += 1
            result = execute_tool_call(canvas, tc, steps_dir=steps_dir, step=step)
            content: List[Dict[str, Any]] = [{"type": "text", "text": result.get("text", "")}]
            if result.get("image_uri"):
                content.append({"type": "image_url", "image_url": {"url": result["image_uri"]}})
            messages.append({"role": "tool", "tool_call_id": tc.get("id", ""), "content": content})

        open_extra = 1 if (canvas.current is not None and canvas.current.points) else 0
        logger.info("第 %d/%d 步：执行 %d 个工具调用，当前 %d 笔。",
                    step, max_steps, len(tool_calls), len(canvas.strokes) + open_extra)

    result = canvas.finish()
    result["metadata"]["agent_steps"] = step
    result["metadata"]["tool_calls"] = tool_calls_total
    return result
