"""Saved model profiles for the authenticated K230 browser controller."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import tempfile
import threading
import uuid

try:
    from .model_keys import (KEY_NAMES, PROVIDER_KEY_NAMES, PROVIDER_LABELS,
                             VISION_PROVIDERS, configured_keys, load_keys)
except ImportError:  # web_app.py also runs directly from /opt/writeapi
    from model_keys import (KEY_NAMES, PROVIDER_KEY_NAMES, PROVIDER_LABELS,
                            VISION_PROVIDERS, configured_keys, load_keys)

ROOT = Path(__file__).resolve().parent
PROFILE_FILE = ROOT / "data" / "model_profiles.json"
MODEL_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/+\-]{0,127}\Z")
PROVIDERS = ("deepseek", *VISION_PROVIDERS)
_lock = threading.RLock()


def _read() -> list[dict]:
    if not PROFILE_FILE.is_file():
        return []
    if PROFILE_FILE.is_symlink():
        raise OSError("模型配置文件不能是符号链接")
    data = json.loads(PROFILE_FILE.read_text(encoding="utf-8"))
    if not isinstance(data, list):
        raise ValueError("模型配置文件格式无效")
    return data


def _write(entries: list[dict]) -> None:
    directory = PROFILE_FILE.parent
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".model-profiles-", dir=directory)
    try:
        if os.name == "posix":
            os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(entries, stream, ensure_ascii=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, PROFILE_FILE)
        if os.name == "posix":
            PROFILE_FILE.chmod(0o600)
    finally:
        Path(temporary).unlink(missing_ok=True)


def _key_for(provider: str, legacy: dict[str, str]) -> str:
    name = PROVIDER_KEY_NAMES[provider]
    return legacy.get(KEY_NAMES[name], "")


def _hint(secret: str) -> str:
    return "••••" + secret[-4:] if len(secret) > 8 else "已保存"


def list_profiles(config: dict) -> list[dict]:
    with _lock:
        legacy = configured_keys(load_keys())
        profiles = []
        for provider in PROVIDERS:
            if provider not in config or not (secret := _key_for(provider, legacy)):
                continue
            profiles.append({"id": f"existing-{provider}", "provider": provider,
                             "provider_label": PROVIDER_LABELS[provider],
                             "model": config[provider]["model"],
                             "key_hint": _hint(secret), "supports_vision": bool(config[provider].get("supports_vision")),
                             "removable": False})
        for entry in _read():
            provider = entry["provider"]
            if provider not in config:
                continue
            secret = entry.get("api_key") or _key_for(provider, legacy)
            if not secret:
                continue
            profiles.append({"id": entry["id"], "provider": provider,
                             "provider_label": PROVIDER_LABELS[provider],
                             "model": entry["model"], "key_hint": _hint(secret),
                             "supports_vision": bool(config[provider].get("supports_vision")),
                             "removable": True})
        return profiles


def resolve_profile(profile_id: str, config: dict) -> tuple[str, str, str]:
    with _lock:
        legacy = configured_keys(load_keys())
        if profile_id.startswith("existing-"):
            provider = profile_id.removeprefix("existing-")
            if provider not in PROVIDERS or provider not in config:
                raise ValueError("保存的模型不存在")
            model = config[provider]["model"]
            secret = _key_for(provider, legacy)
        else:
            entry = next((item for item in _read() if item.get("id") == profile_id), None)
            if entry is None or entry.get("provider") not in config:
                raise ValueError("保存的模型不存在")
            provider = entry["provider"]
            model = entry["model"]
            secret = entry.get("api_key") or _key_for(provider, legacy)
        if not secret:
            raise ValueError("该模型尚未配置密钥")
        return provider, model, secret


def add_profile(provider: str, model: str, api_key: str, config: dict) -> list[dict]:
    if provider not in PROVIDERS or provider not in config:
        raise ValueError("请选择可添加的服务商")
    if not isinstance(model, str) or MODEL_PATTERN.fullmatch(model.strip()) is None:
        raise ValueError("模型名称格式无效")
    if not isinstance(api_key, str) or len(api_key) > 4096 or any(ord(c) < 32 for c in api_key):
        raise ValueError("密钥格式无效")
    key = api_key.strip()
    if not key and not _key_for(provider, configured_keys(load_keys())):
        raise ValueError("请输入该模型的 API 密钥")
    with _lock:
        entries = _read()
        if len(entries) >= 32:
            raise ValueError("最多保存 32 个模型")
        if any(item.get("provider") == provider and item.get("model") == model.strip() for item in entries):
            raise ValueError("该模型已经添加")
        entries.append({"id": uuid.uuid4().hex, "provider": provider,
                        "model": model.strip(), "api_key": key})
        _write(entries)
    return list_profiles(config)


def remove_profile(profile_id: str, config: dict) -> list[dict]:
    with _lock:
        entries = _read()
        remaining = [entry for entry in entries if entry.get("id") != profile_id]
        if len(remaining) == len(entries):
            raise ValueError("只能删除自行添加的模型")
        _write(remaining)
    return list_profiles(config)
