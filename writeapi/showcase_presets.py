"""Names and source images shared by the preview and writing pages."""

from __future__ import annotations

from pathlib import Path

ASSETS = Path(__file__).resolve().parent / "static" / "idioms"
PRESETS = (
    ("longfeifengwu", "龙飞凤舞", "笔势舒展，轻重交错"),
    ("xingyunliushui", "行云流水", "连贯流动，自然起落"),
    ("yitihecheng", "一气呵成", "一气贯通，收放有度"),
    ("bizuolongshe", "笔走龙蛇", "纵横疾徐，线条有力"),
)


def preset_items() -> list[dict[str, str]]:
    return [
        {"id": key, "text": text, "note": note,
         "preview": f"/static/idioms/{key}-source.png"}
        for key, text, note in PRESETS
    ]


def preset_source(key: str) -> Path | None:
    if key not in {item[0] for item in PRESETS}:
        return None
    return ASSETS / f"{key}-source.png"
