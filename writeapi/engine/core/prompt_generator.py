"""调用 DeepSeek V4 Flash，把「用户的提示词/需求」丰富成完整分析提示词。

核心思想：用户给一句话（或一段需求），DeepSeek 理解其意图后，把它扩写成
一段完整、自洽、可直接作为视觉大模型（GPT-6 Astra 等）System Prompt 的
「书法笔迹提取提示词」。

只有一套通用元提示词（PROMPT_GENERATOR_META），用户提示词作为核心占位符
``__USER_PROMPT__`` 插入；目标字作为可选的 ``__CHARACTER__`` 上下文。
"""

from __future__ import annotations

import logging
from typing import Any, Optional

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# 通用元提示词：告诉 DeepSeek 如何把「用户提示词」丰富成分析提示词
# 占位符 __USER_PROMPT__（用户的核心需求） / __CHARACTER__（可选目标字）
# ---------------------------------------------------------------------------
PROMPT_GENERATOR_META: str = """你是一位顶级的提示词工程师，专门为视觉大模型撰写「书法笔迹提取」提示词。

【你的任务】
用户会给你一段关于本次书法笔迹提取的「需求与提示词」。请你：
1. 准确理解用户的意图（目标字、书体、笔法关注点、笔画划分、特殊要求等）；
2. 在忠实保留用户意图的基础上，把它丰富、扩展成一段完整、自洽、可直接作为视觉大模型 System Prompt 使用的提示词文本。
用户的提示词是本次工作的核心，你必须围绕它展开，不要偏离、不要擅自替换成通用套路。

【用户的原始提示词 / 需求】
__USER_PROMPT__

【目标字】（若为「无」则忽略，让模型按图片自行识别）
__CHARACTER__

【你必须补充的通用框架】（无论用户是否提到，最终提示词都必须包含）
1. 角色设定：把视觉大模型设定为「精通书法的书法家与笔迹分析专家」，只做笔迹提取，不做审美评价或文字讲解。
2. 任务目标：识别图片中所有笔画（或连续运笔单元），输出坐标(x,y)、压力z、速度v、笔顺order、笔画类型stroke_type，并还原起笔→行笔→收笔的笔势（草书则还原使转/连绵/牵丝）。
3. 坐标约定：以图片左上角为原点，x/y 归一化到 0-1，保留两位小数。
4. 压力/速度编码：z 0=极轻极细极淡、1=极重极粗极浓；v 0=极慢（顿笔驻笔）、1=极快（出锋疾行）。
5. 输出 JSON schema（必须完整给出并附示例）：
   metadata{char, analysis_confidence} + characters[{char, strokes[{order, stroke_type, confidence, points[{x,y,z,v}]}]}]
6. 硬性约束：只输出一个 JSON 对象、不加解释或 Markdown 代码块标记；不臆造、不遗漏；长笔画 4-12 个关键点以覆盖转折与提按；整体置信度写入 metadata.analysis_confidence。

【输出要求】
只输出这段 System Prompt 文本本身。不要加任何解释、前言、标题、或 Markdown 代码块标记。"""


def build_generator_user_prompt(user_prompt: str = "", character: str = "") -> str:
    """把「用户提示词 + 可选目标字」填入通用元提示词。"""
    up = user_prompt.strip() if user_prompt and user_prompt.strip() else "（无特殊要求，请按通用书法笔迹提取处理）"
    char = character.strip() if character and character.strip() else "无"
    return (
        PROMPT_GENERATOR_META
        .replace("__USER_PROMPT__", up)
        .replace("__CHARACTER__", char)
    )


def _extract_text(message: dict) -> str:
    """从模型返回的 message 中稳健提取正文（兼容 content 为 str/list/None）。"""
    content: Any = message.get("content", "")
    if isinstance(content, str):
        text = content
    elif isinstance(content, list):
        parts: list = []
        for item in content:
            if isinstance(item, dict) and item.get("type") == "text":
                parts.append(str(item.get("text", "")))
            elif isinstance(item, str):
                parts.append(item)
        text = "".join(parts)
    else:
        text = ""
    return text.strip()


def _prompt_is_complete(text: str) -> bool:
    """判断生成的提示词是否完整可用。

    推理模型（DeepSeek V4 Flash）偶发因 reasoning 吃掉输出预算，导致正文在
    JSON schema 中间被截断——尤其会丢掉「x/y/z/v 归一化 0-1」这条硬约束，
    下游视觉模型于是把 x/y 输出成绝对像素坐标，最终渲染成空白。
    这里做最小完整性校验：必须有归一化约束 + 关键字段 + 配平的大括号。
    """
    if not text:
        return False
    # 归一化约束（防空白 BUG 的关键，缺了它坐标可能变像素值）
    if not any(mark in text for mark in ("归一化", "0-1", "0~1", "0到1")):
        return False
    # schema 关键字段必须齐全
    for key in ("stroke_type", "order", "points", '"x"', '"y"', '"z"', '"v"'):
        if key not in text:
            return False
    # JSON schema 示例的大括号必须配平（截断时会缺右括号）
    if text.count("{") < 2 or text.count("{") != text.count("}"):
        return False
    return True


def generate_analysis_prompt(
    adapter,
    provider_name: str,
    user_prompt: str = "",
    character: str = "",
    model_override: Optional[str] = None,
    temperature: float = 0.0,
    max_tokens: int = 16000,
    max_retries: int = 3,
) -> str:
    """调用 DeepSeek 把「用户提示词」丰富成完整分析提示词，返回提示词文本。

    参数
    ----
    user_prompt : 用户的核心需求/提示词（本次工作的核心，会被插入 __USER_PROMPT__）
    character   : 可选的目标字名（仅作上下文，不是硬约束）

    推理模型偶发「只吐 reasoning、content 为空/被截断」，这里自动重试 +
    max_tokens 翻倍 + 完整性校验；仍失败则抛出明确错误。
    """
    user_msg = build_generator_user_prompt(user_prompt, character)
    cur_max = max_tokens
    for attempt in range(1, max_retries + 1):
        message = adapter.chat(
            provider_name=provider_name,
            messages=[
                {"role": "system", "content": "你是一位顶级的提示词工程师。"},
                {"role": "user", "content": user_msg},
            ],
            model_override=model_override,
            temperature=temperature,
            max_tokens=cur_max,
        )
        text = _extract_text(message)
        if text and _prompt_is_complete(text):
            return text
        if not text:
            rc = message.get("reasoning_content", "")
            logger.warning(
                "第 %d/%d 次生成返回空 content（reasoning %d 字），重试……",
                attempt, max_retries, len(rc) if isinstance(rc, str) else 0,
            )
        else:
            # 正文被截断（常见：reasoning 吃掉预算，schema 未写完）
            logger.warning(
                "第 %d/%d 次生成的提示词不完整（疑似被截断，正文 %d 字），"
                "将 max_tokens 翻倍重试……",
                attempt, max_retries, len(text),
            )
            cur_max = max(int(cur_max * 2), cur_max + 2048)
    raise ValueError(
        f"模型连续 {max_retries} 次返回空内容或不完整内容。"
        "请稍后重试，或增大 --max-tokens 后再试。"
    )


# 向后兼容别名：历史上按「草书」单独命名过，现统一走同一套通用元提示词
def generate_caoshu_prompt(
    adapter,
    provider_name: str,
    character: str = "",
    extra_instructions: str = "",
    model_override: Optional[str] = None,
    temperature: float = 0.0,
    max_tokens: int = 16000,
    max_retries: int = 3,
) -> str:
    """兼容旧调用：等价于 generate_analysis_prompt（不再区分书体版本）。"""
    return generate_analysis_prompt(
        adapter, provider_name,
        user_prompt=extra_instructions, character=character,
        model_override=model_override, temperature=temperature,
        max_tokens=max_tokens, max_retries=max_retries,
    )
