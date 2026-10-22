"""图片输入处理与预处理。

支持三种输入方式：
- 本地文件绝对路径
- HTTP/HTTPS URL
- Base64 Data URI（data:image/...;base64,...），也兼容裸 Base64 字符串

所有图片统一转换为 RGB、必要时按最大边长缩放，再编码为 Base64 Data URI，
供视觉大模型直接消费。
"""

from __future__ import annotations

import base64
import io
import logging
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Tuple

import requests
from PIL import Image, UnidentifiedImageError

logger = logging.getLogger(__name__)


class ImageProcessingError(Exception):
    """图片处理异常的基类。"""


_DATA_URI_RE = re.compile(r"^data:(?P<mime>[^;,]+);base64,(?P<data>.+)$", re.DOTALL)
_BASE64_RE = re.compile(r"^[A-Za-z0-9+/=\s]+$")

# 默认请求头，避免部分图床拒绝脚本请求
_HTTP_HEADERS = {"User-Agent": "Mozilla/5.0 (CalligraphyStrokeExtractor/1.0)"}


@dataclass
class PreparedImage:
    """预处理完成的图片，可直接发送给视觉大模型。"""

    data_uri: str   # base64 Data URI
    mime_type: str  # 图片 MIME 类型
    width: int      # 处理后图片宽度（像素）
    height: int     # 处理后图片高度（像素）
    source: str     # 原始输入来源


def load_image(source: str, max_size: int = 2048) -> PreparedImage:
    """加载并预处理图片。

    参数
    ----
    source   : 本地路径 / URL / Data URI / 裸 Base64
    max_size : 最大边长（像素），超过则等比缩放；0 表示不缩放

    返回
    ----
    PreparedImage
    """
    source = (source or "").strip()
    if not source:
        raise ImageProcessingError("图片输入为空，请提供 --image 参数。")

    image, mime_type = _decode(source)
    image = image.convert("RGB")  # 统一为 RGB，去除 RGBA/灰度等差异

    if max_size and max(image.size) > max_size:
        logger.info("图片尺寸 %s 超过限制 %d，等比缩放……", image.size, max_size)
        image = _downscale(image, max_size)

    data_uri = _to_data_uri(image)
    return PreparedImage(
        data_uri=data_uri,
        mime_type=mime_type,
        width=image.width,
        height=image.height,
        source=source,
    )


# ---------------------------------------------------------------------------
# 解码
# ---------------------------------------------------------------------------
def _decode(source: str) -> Tuple[Image.Image, str]:
    """把输入源解码为 PIL.Image 与 MIME 类型。"""
    # 1) Data URI
    match = _DATA_URI_RE.match(source)
    if match:
        mime = match.group("mime")
        raw = base64.b64decode(match.group("data"))
        return _open_bytes(raw, mime)

    # 2) HTTP/HTTPS URL
    if source.lower().startswith(("http://", "https://")):
        try:
            resp = requests.get(source, headers=_HTTP_HEADERS, timeout=60)
            resp.raise_for_status()
        except requests.exceptions.RequestException as exc:
            raise ImageProcessingError(f"下载图片失败：{exc}") from exc
        content_type = resp.headers.get("Content-Type", "").split(";")[0].strip()
        mime = content_type or _guess_mime(resp.content)
        return _open_bytes(resp.content, mime)

    # 3) 本地文件路径
    path = Path(source).expanduser()
    if path.is_file():
        mime = _mime_from_path(path)
        try:
            return Image.open(path), mime
        except (UnidentifiedImageError, OSError) as exc:
            raise ImageProcessingError(f"无法读取图片文件 {source}：{exc}") from exc

    # 4) 裸 Base64 字符串（兼容没有 data: 前缀的情况）
    if _BASE64_RE.match(source):
        raw = base64.b64decode(source)
        mime = _guess_mime(raw)
        return _open_bytes(raw, mime)

    raise ImageProcessingError(
        f"无法识别的图片输入：{source[:80]}。"
        "请提供本地路径、HTTP(S) URL、Data URI 或 Base64 字符串。"
    )


def _open_bytes(raw: bytes, mime: str) -> Tuple[Image.Image, str]:
    """从字节流打开图片。"""
    try:
        image = Image.open(io.BytesIO(raw))
        image.load()  # 立即解码，尽早暴露损坏文件
    except (UnidentifiedImageError, OSError) as exc:
        raise ImageProcessingError(f"无法解码图片内容（{mime}）：{exc}") from exc
    return image, mime


# ---------------------------------------------------------------------------
# 工具函数
# ---------------------------------------------------------------------------
def _downscale(image: Image.Image, max_size: int) -> Image.Image:
    """等比缩放图片，使最大边长不超过 max_size。"""
    image.thumbnail((max_size, max_size), Image.Resampling.LANCZOS)
    return image


def _to_data_uri(image: Image.Image) -> str:
    """把 PIL.Image 编码为 PNG 的 Base64 Data URI（无损、兼容性最好）。"""
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    encoded = base64.b64encode(buffer.getvalue()).decode("ascii")
    return f"data:image/png;base64,{encoded}"


def _mime_from_path(path: Path) -> str:
    """根据文件后缀推断 MIME 类型。"""
    ext = path.suffix.lower()
    mapping = {
        ".png": "image/png",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".webp": "image/webp",
        ".bmp": "image/bmp",
        ".gif": "image/gif",
        ".tif": "image/tiff",
        ".tiff": "image/tiff",
    }
    return mapping.get(ext, "image/png")


def _guess_mime(raw: bytes) -> str:
    """根据文件头魔数推断 MIME 类型。"""
    if raw[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if raw[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return "image/webp"
    if raw[:2] == b"BM":
        return "image/bmp"
    if raw[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    return "image/png"
