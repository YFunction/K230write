"""Private, per-user API key storage for the local WSL web service."""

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


def key_status() -> dict[str, bool]:
    keys = load_keys()
    existing = dotenv_values(ENGINE_ENV_FILE) if ENGINE_ENV_FILE.is_file() else {}
    return {name: bool(keys.get(env) or os.environ.get(env) or existing.get(env))
            for name, env in KEY_NAMES.items()}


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
