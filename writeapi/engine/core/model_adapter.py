"""多模型视觉大模型适配层。

统一走 OpenAI 兼容接口（``POST {base_url}/chat/completions``），
通过配置文件切换不同厂家。API Key 仅从环境变量读取，绝不硬编码。
"""

from __future__ import annotations

import logging
import random
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

import requests

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# 自定义异常
# ---------------------------------------------------------------------------
class ModelAdapterError(Exception):
    """模型适配层所有异常的基类。"""


class ProviderNotConfiguredError(ModelAdapterError):
    """请求的供应商在配置文件中不存在。"""


class MissingAPIKeyError(ModelAdapterError):
    """供应商要求 API Key，但对应环境变量未设置。"""


class AuthenticationError(ModelAdapterError):
    """API Key 无效或没有权限（HTTP 401/403）。"""


class RateLimitError(ModelAdapterError):
    """触发 API 限流（HTTP 429）。"""


class ModelAPIError(ModelAdapterError):
    """模型服务返回其它错误（HTTP 4xx/5xx）。"""


class ModelTimeoutError(ModelAdapterError):
    """请求超时或连接失败。"""


class EmptyResponseError(ModelAdapterError):
    """模型返回了空内容。"""


# ---------------------------------------------------------------------------
# 供应商配置
# ---------------------------------------------------------------------------
@dataclass
class ProviderConfig:
    """单个供应商的配置。"""

    name: str
    base_url: str
    model: str
    api_key_env: str = ""
    api_key: str = ""
    auth_scheme: str = "bearer"  # bearer | x-api-key | none
    json_mode: bool = False      # 是否发送 response_format=json_object
    supports_vision: bool = True
    max_tokens_param: str = "max_tokens"  # 部分推理模型需改为 max_completion_tokens
    send_temperature: bool = True  # 部分推理模型不接受自定义 temperature
    extra_headers: Dict[str, str] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, name: str, data: Dict[str, Any]) -> "ProviderConfig":
        """从配置字典构造 ProviderConfig，过滤未知字段。"""
        allowed = {
            "base_url",
            "model",
            "api_key_env",
            "api_key",
            "auth_scheme",
            "json_mode",
            "supports_vision",
            "max_tokens_param",
            "send_temperature",
            "extra_headers",
        }
        kwargs = {k: v for k, v in data.items() if k in allowed}
        return cls(name=name, **kwargs)

    @property
    def endpoint(self) -> str:
        """完整的 chat/completions 端点地址。"""
        return self.base_url.rstrip("/") + "/chat/completions"


# ---------------------------------------------------------------------------
# 适配层
# ---------------------------------------------------------------------------
class ModelAdapter:
    """多供应商视觉大模型适配器。"""

    def __init__(
        self,
        providers: Dict[str, ProviderConfig],
        request_config: Optional[Dict[str, Any]] = None,
    ) -> None:
        self.providers = providers
        self.request_config = request_config or {}

    # -- 构造 ---------------------------------------------------------------
    @classmethod
    def from_config(cls, config: Dict[str, Any]) -> "ModelAdapter":
        """从完整配置文件（config.json 解析结果）构造适配器。"""
        provider_dicts = config.get("providers", {})
        providers: Dict[str, ProviderConfig] = {}
        for name, data in provider_dicts.items():
            providers[name] = ProviderConfig.from_dict(name, data)
        return cls(providers=providers, request_config=config.get("request", {}))

    # -- 查询 ---------------------------------------------------------------
    def list_providers(self) -> List[str]:
        """返回所有已配置供应商的名称。"""
        return list(self.providers.keys())

    def get_provider(self, name: str, require_vision: bool = True) -> ProviderConfig:
        """按名称获取供应商，不存在时抛出异常。

        require_vision=True 时仅允许 supports_vision 的供应商（用于视觉调用）；
        纯文本调用（如生成提示词）传 require_vision=False。
        """
        if name not in self.providers:
            raise ProviderNotConfiguredError(
                f"供应商 '{name}' 不存在。可用供应商: {', '.join(self.list_providers())}"
            )
        provider = self.providers[name]
        if require_vision and not provider.supports_vision:
            raise ModelAdapterError(
                f"供应商 '{name}' 不支持视觉输入，请更换其它供应商。"
            )
        return provider

    # -- 核心调用 -----------------------------------------------------------
    def analyze_image(
        self,
        provider_name: str,
        images: List[str],
        system_prompt: str,
        user_prompt: str,
        model_override: Optional[str] = None,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
    ) -> str:
        """将一张或多张图片发送给视觉大模型，返回模型的文本回复。

        参数
        ----
        provider_name : 供应商名称（如 openai / zhipu / ollama）
        images        : 图片的 base64 Data URI 列表（按顺序依次作为图片输入）
        system_prompt : System Prompt
        user_prompt   : User Prompt（与图片一起发送）
        model_override: 临时覆盖配置中的模型名
        temperature   : 临时覆盖采样温度
        max_tokens    : 临时覆盖最大输出 token 数

        返回
        ----
        模型输出的文本内容（通常为 JSON 字符串）。
        """
        provider = self.get_provider(provider_name)
        self._resolve_api_key(provider)

        model = model_override or provider.model
        temp = temperature if temperature is not None else self.request_config.get("temperature", 0.2)
        max_tok = max_tokens if max_tokens is not None else self.request_config.get("max_tokens")
        timeout = self.request_config.get("timeout", 180)
        max_retries = int(self.request_config.get("max_retries", 3))

        payload = self._build_payload(provider, model, images, system_prompt, user_prompt, temp, max_tok)
        headers = self._build_headers(provider)

        logger.info("调用供应商 [%s] 模型 [%s]（端点 %s，图片 %d 张）", provider_name, model, provider.endpoint, len(images))

        data = self._post_with_retry(provider.endpoint, headers, payload, timeout, max_retries)
        content = self._parse_choice(data)
        if not content:
            raise EmptyResponseError("模型返回了空内容，请重试或更换模型。")
        return content

    def chat(
        self,
        provider_name: str,
        messages: List[Dict[str, Any]],
        tools: Optional[List[Dict[str, Any]]] = None,
        model_override: Optional[str] = None,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        tool_choice: str = "auto",
    ) -> Dict[str, Any]:
        """通用多轮对话调用（支持工具/函数调用）。

        参数
        ----
        provider_name : 供应商名称
        messages      : 完整消息列表（可含图片 content 数组、assistant 的 tool_calls、tool 结果）
        tools         : 工具 schema 列表（OpenAI function calling 格式）
        model_override/ temperature / max_tokens : 临时覆盖配置
        tool_choice   : "auto" / "none" / "required"

        返回
        ----
        choices[0].message 完整字典（含 content 与 tool_calls）。
        """
        provider = self.get_provider(provider_name, require_vision=False)
        self._resolve_api_key(provider)

        model = model_override or provider.model
        temp = temperature if temperature is not None else self.request_config.get("temperature", 0.2)
        max_tok = max_tokens if max_tokens is not None else self.request_config.get("max_tokens")
        timeout = self.request_config.get("timeout", 180)
        max_retries = int(self.request_config.get("max_retries", 3))

        payload: Dict[str, Any] = {
            "model": model,
            "messages": messages,
        }
        if provider.send_temperature:
            payload["temperature"] = temp
        if max_tok:
            payload[provider.max_tokens_param] = max_tok
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = tool_choice

        headers = self._build_headers(provider)
        logger.info(
            "调用供应商 [%s] 模型 [%s]（消息 %d 条，工具 %d 个）",
            provider_name, model, len(messages), len(tools or []),
        )
        data = self._post_with_retry(provider.endpoint, headers, payload, timeout, max_retries)
        return self._parse_message(data)

    # -- 内部实现 -----------------------------------------------------------
    def _resolve_api_key(self, provider: ProviderConfig) -> None:
        """优先使用 ProviderConfig.api_key，否则从环境变量读取。"""
        if provider.api_key:
            return
        if not provider.api_key_env:
            # 无密钥供应商（如 Ollama），无需处理
            return
        import os

        key = os.environ.get(provider.api_key_env, "").strip()
        if not key:
            raise MissingAPIKeyError(
                f"供应商 '{provider.name}' 缺少 API Key。"
                f"请设置环境变量 {provider.api_key_env}（或在 .env 文件中配置）。"
            )
        provider.api_key = key

    def _build_headers(self, provider: ProviderConfig) -> Dict[str, str]:
        """构造 HTTP 请求头，按 auth_scheme 附加认证信息。"""
        headers: Dict[str, str] = {
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        if provider.extra_headers:
            headers.update(provider.extra_headers)
        if provider.auth_scheme == "bearer" and provider.api_key:
            headers["Authorization"] = f"Bearer {provider.api_key}"
        elif provider.auth_scheme == "x-api-key" and provider.api_key:
            headers["x-api-key"] = provider.api_key
        # auth_scheme == "none" 时不添加任何认证头
        return headers

    def _build_payload(
        self,
        provider: ProviderConfig,
        model: str,
        images: List[str],
        system_prompt: str,
        user_prompt: str,
        temperature: float,
        max_tokens: Optional[int],
    ) -> Dict[str, Any]:
        """构造 OpenAI 兼容的请求体。"""
        user_content: List[Dict[str, Any]] = []
        if user_prompt:
            user_content.append({"type": "text", "text": user_prompt})
        for uri in images:
            user_content.append(
                {"type": "image_url", "image_url": {"url": uri}}
            )

        payload: Dict[str, Any] = {
            "model": model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_content},
            ],
        }
        if provider.send_temperature:
            payload["temperature"] = temperature
        if max_tokens:
            payload[provider.max_tokens_param] = max_tokens
        # json_object 模式：仅 OpenAI 等少数供应商稳定支持，按配置开关
        if provider.json_mode:
            payload["response_format"] = {"type": "json_object"}
        return payload

    def _post_with_retry(
        self,
        url: str,
        headers: Dict[str, str],
        payload: Dict[str, Any],
        timeout: float,
        max_retries: int,
    ) -> Dict[str, Any]:
        """发送 POST 请求，对超时 / 429 / 5xx 做指数退避重试。"""
        attempt = 0
        while True:
            try:
                resp = requests.post(url, headers=headers, json=payload, timeout=timeout)
            except requests.exceptions.Timeout as exc:
                raise ModelTimeoutError(f"请求超时（{timeout}s）。") from exc
            except requests.exceptions.ConnectionError as exc:
                if attempt >= max_retries:
                    raise ModelTimeoutError(
                        f"连接失败：{exc}。请检查网络或 base_url 是否正确。"
                    ) from exc
                attempt += 1
                self._sleep(attempt)
                continue
            except requests.exceptions.RequestException as exc:
                raise ModelAPIError(f"请求异常：{exc}") from exc

            status = resp.status_code

            # 成功
            if status == 200:
                try:
                    return resp.json()
                except ValueError as exc:
                    raise ModelAPIError(f"无法解析响应 JSON：{resp.text[:500]}") from exc

            # 认证失败
            if status in (401, 403):
                raise AuthenticationError(
                    f"认证失败（HTTP {status}）。请检查 API Key 是否正确。响应：{resp.text[:500]}"
                )

            # 限流：指数退避重试
            if status == 429:
                if attempt >= max_retries:
                    raise RateLimitError(
                        f"触发限流（HTTP 429），重试 {max_retries} 次后仍失败。响应：{resp.text[:500]}"
                    )
                attempt += 1
                logger.warning("触发限流（429），第 %d 次重试……", attempt)
                self._sleep(attempt, base=3.0)
                continue

            # 服务器错误：指数退避重试
            if status >= 500:
                if attempt >= max_retries:
                    raise ModelAPIError(
                        f"服务器错误（HTTP {status}），重试后仍失败。响应：{resp.text[:500]}"
                    )
                attempt += 1
                logger.warning("服务器错误（%d），第 %d 次重试……", status, attempt)
                self._sleep(attempt)
                continue

            # 其它 4xx 错误：直接抛出
            raise ModelAPIError(f"请求失败（HTTP {status}）：{resp.text[:500]}")

    @staticmethod
    def _sleep(attempt: int, base: float = 2.0) -> None:
        """指数退避 + 抖动，避免重试风暴。"""
        delay = base * (2 ** (attempt - 1)) + random.uniform(0, 0.5)
        time.sleep(delay)

    @staticmethod
    def _parse_choice(data: Dict[str, Any]) -> str:
        """从 chat/completions 响应中提取文本内容。

        兼容 content 为字符串或列表（含 reasoning_content 的模型）两种情况。
        """
        try:
            message = data["choices"][0]["message"]
        except (KeyError, IndexError, TypeError) as exc:
            raise EmptyResponseError(f"响应缺少 choices/message 字段：{data}") from exc

        content = message.get("content")
        if isinstance(content, str):
            return content.strip()
        if isinstance(content, list):
            parts: List[str] = []
            for item in content:
                if isinstance(item, dict) and item.get("type") == "text":
                    parts.append(str(item.get("text", "")))
                elif isinstance(item, str):
                    parts.append(item)
            return "".join(parts).strip()
        return ""

    @staticmethod
    def _parse_message(data: Dict[str, Any]) -> Dict[str, Any]:
        """从 chat/completions 响应中提取完整 assistant message 字典。

        兼容 content 为字符串 / 列表 / None，以及含 tool_calls 的响应。
        """
        try:
            message = data["choices"][0]["message"]
        except (KeyError, IndexError, TypeError) as exc:
            raise EmptyResponseError(f"响应缺少 choices/message 字段：{data}") from exc
        if not isinstance(message, dict):
            raise EmptyResponseError(f"message 字段类型异常：{message}")
        return message
