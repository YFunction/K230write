"""Private, per-user API key storage for the local web service."""

from __future__ import annotations

import json
import os
import tempfile
import threading
from pathlib import Path

from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parent
KEY_FILE = ROOT / "data" / "model_keys.json"
LEGACY_KEY_FILE = Path.home() / ".config" / "writeapi" / "model_keys.json"
ENGINE_ENV_FILE = ROOT / "engine" / ".env"
KEY_NAMES = {
    "micuapi": "MICUAPI_API_KEY",
    "deepseek": "DEEPSEEK_API_KEY",
    "openai": "OPENAI_API_KEY",
    "zhipu": "ZHIPU_API_KEY",
    "moonshot": "MOONSHOT_API_KEY",
    "qwen": "DASHSCOPE_API_KEY",
    "siliconflow": "SILICONFLOW_API_KEY",
    "gemini": "GEMINI_API_KEY",
    "routerteam": "ROUTERTEAM_API_KEY",
}
VISION_PROVIDERS = ("astra", "routerteam", "openai", "gemini", "qwen", "zhipu", "siliconflow", "moonshot")
PROVIDER_KEY_NAMES = {"astra": "micuapi", **{name: name for name in KEY_NAMES if name != "micuapi"}}
PROVIDER_LABELS = {
    "astra": "MicuAPI", "routerteam": "RouterTeam · GPT Astra", "openai": "OpenAI", "gemini": "Gemini",
    "qwen": "通义千问", "zhipu": "智谱", "siliconflow": "硅基流动",
    "moonshot": "Moonshot", "deepseek": "DeepSeek",
}
_lock = threading.RLock()


def _read() -> dict[str, str]:
    path = KEY_FILE if KEY_FILE.exists() else LEGACY_KEY_FILE
    if not path.is_file():
        return {}
    if path.is_symlink():
        raise OSError("密钥文件不能是符号链接")
    with path.open("r", encoding="utf-8") as stream:
        data = json.load(stream)
    if not isinstance(data, dict):
        raise ValueError("密钥文件格式无效")
    return {env: value for env, value in data.items()
            if env in KEY_NAMES.values() and isinstance(value, str) and value}


def load_keys() -> dict[str, str]:
    with _lock:
        return _read()


def configured_keys(saved: dict[str, str]) -> dict[str, str]:
    existing = dotenv_values(ENGINE_ENV_FILE) if ENGINE_ENV_FILE.is_file() else {}
    return {env: key for env in KEY_NAMES.values()
            if (key := saved.get(env) or os.environ.get(env) or existing.get(env))}


def key_status() -> dict[str, bool]:
    keys = configured_keys(load_keys())
    return {name: env in keys for name, env in KEY_NAMES.items()}


def save_keys(values: dict[str, str]) -> dict[str, bool]:
    """Replace only nonblank supplied keys; never return or log a secret value."""
    if not isinstance(values, dict) or not values:
        raise ValueError("请输入至少一项密钥")
    updates = {}
    for name, value in values.items():
        if name not in KEY_NAMES or not isinstance(value, str):
            raise ValueError("密钥字段无效")
        key = value.strip()
        if not key or len(key) > 4096 or any(ord(c) < 32 for c in key):
            raise ValueError("密钥不能为空、超过 4096 字符或包含控制字符")
        updates[KEY_NAMES[name]] = key
    with _lock:
        merged = {**_read(), **updates}
        directory = KEY_FILE.parent
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        if os.name == "posix":
            directory.chmod(0o700)
        fd, temp_name = tempfile.mkstemp(prefix=".model_keys-", dir=directory)
        try:
            if os.name == "posix":
                os.fchmod(fd, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                json.dump(merged, stream, ensure_ascii=False)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temp_name, KEY_FILE)
            if os.name == "posix":
                KEY_FILE.chmod(0o600)
        finally:
            Path(temp_name).unlink(missing_ok=True)
    return key_status()
