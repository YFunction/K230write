"""Cache normalized model keypoints by source-image SHA-256 and analysis settings."""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
from pathlib import Path
from typing import Any


CACHE_ROOT = Path(__file__).resolve().parents[2] / "data" / "keypoint_cache"
CACHE_VERSION = 1
POINT_FIELDS = ("x", "y", "z", "v")
CACHE_FILE = re.compile(r"[0-9a-f]{64}/[0-9a-f]{20}\.json")
CJK = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\U00020000-\U000323af]")


def cache_path(image: Path, *, char: str, script: str, provider: str,
               model: str, prompt: str, prompt_literal: bool,
               prompt_provider: str, prompt_max_tokens: int, skip_design: bool,
               stroke_count: int | None, config: dict) -> tuple[Path, str]:
    image_hash = hashlib.sha256(image.read_bytes()).hexdigest()
    prompt_file = Path(prompt) if prompt and not prompt_literal else None
    prompt_identity = (hashlib.sha256(prompt_file.read_bytes()).hexdigest()
                       if prompt_file and prompt_file.is_file() else prompt)
    provider_config = config.get("providers", {}).get(provider, {})
    analysis = {
        "version": CACHE_VERSION,
        "char": char,
        "script": script,
        "provider": provider,
        "model": model,
        "endpoint": provider_config.get("base_url"),
        "prompt": prompt_identity,
        "prompt_provider": prompt_provider,
        "prompt_max_tokens": prompt_max_tokens,
        "skip_design": skip_design,
        "stroke_count": stroke_count,
        "max_image_size": config.get("request", {}).get("max_image_size"),
        "prompt_builder_sha256": hashlib.sha256(
            (Path(__file__).with_name("prompt_builder.py")).read_bytes()).hexdigest(),
        "prompt_generator_sha256": hashlib.sha256(
            (Path(__file__).with_name("prompt_generator.py")).read_bytes()).hexdigest(),
    }
    settings_hash = hashlib.sha256(json.dumps(
        analysis, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()[:20]
    return CACHE_ROOT / image_hash / f"{settings_hash}.json", image_hash


def keypoints_only(result: dict) -> list[dict]:
    """Keep only the fields needed to reconstruct the 2D writing paths."""
    characters = []
    for character in result.get("characters", []):
        saved = {key: character[key] for key in ("char", "character") if key in character}
        saved["strokes"] = []
        for stroke in character.get("strokes", []):
            points = [{key: point[key] for key in POINT_FIELDS if key in point}
                      for point in stroke.get("points", [])]
            if points:
                saved["strokes"].append({
                    "order": stroke.get("order", len(saved["strokes"]) + 1),
                    "stroke_type": stroke.get("stroke_type", ""),
                    "points": points,
                })
        characters.append(saved)
    return characters


def _valid(characters: Any) -> bool:
    if not isinstance(characters, list) or not characters:
        return False
    count = 0
    for character in characters:
        if not isinstance(character, dict) or not isinstance(character.get("strokes"), list):
            return False
        for stroke in character["strokes"]:
            if not isinstance(stroke, dict) or not isinstance(stroke.get("points"), list):
                return False
            for point in stroke["points"]:
                if not isinstance(point, dict) or any(key not in point for key in POINT_FIELDS):
                    return False
                try:
                    if any(not math.isfinite(float(point[key])) or
                           not 0 <= float(point[key]) <= 1 for key in POINT_FIELDS):
                        return False
                except (TypeError, ValueError, OverflowError):
                    return False
                count += 1
    return count > 0


def load_keypoints(path: Path) -> list[dict] | None:
    try:
        characters = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, OSError, ValueError):
        return None
    return characters if _valid(characters) else None


def cache_inventory() -> dict:
    """Describe saved keypoints without returning their coordinates or prompts."""
    entries = []
    invalid = 0
    for path in CACHE_ROOT.glob("*/*.json"):
        if not CACHE_FILE.fullmatch(path.relative_to(CACHE_ROOT).as_posix()):
            continue
        characters = load_keypoints(path)
        try:
            metadata = path.stat()
        except OSError:
            continue
        if characters is None:
            invalid += 1
            continue
        labels = [str(character.get("char") or character.get("character") or "")
                  for character in characters]
        # Some model responses repeat the complete phrase in every record.
        if labels and len(labels[0]) > 1 and all(label == labels[0] for label in labels):
            labels = labels[:1]
        text = "".join(labels)
        entries.append({
            "text": text,
            "glyphs": list(dict.fromkeys(CJK.findall(text))),
            "image_sha256": path.parent.name,
            "settings_hash": path.stem,
            "stroke_count": sum(len(character["strokes"]) for character in characters),
            "bytes": metadata.st_size,
            "updated_at": metadata.st_mtime,
        })
    entries.sort(key=lambda entry: entry["updated_at"], reverse=True)
    return {
        "entries": entries,
        "glyphs": sorted({glyph for entry in entries for glyph in entry["glyphs"]}),
        "invalid_count": invalid,
        "bytes": sum(entry["bytes"] for entry in entries),
    }


def save_keypoints(path: Path, result: dict) -> None:
    characters = keypoints_only(result)
    if not _valid(characters):
        raise ValueError("模型结果没有可缓存的关键点")
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        temporary.write_text(json.dumps(characters, ensure_ascii=False,
                                        separators=(",", ":")), encoding="utf-8")
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
