"""Local, stream-only attachment protocol. No caller-selected persistence root."""

import base64
import os
import stat
from pathlib import Path

from loguru import logger

from ..dependencies import base_paths
from ..store import session_repository
from ..store.input_history_repo import history_text as history_text, merge_history as merge_history, seed_history as seed_history
from .image_utils import compress_image_bytes, iter_decoded_image

_MIME_MAP = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".bmp": "image/bmp",
}
_DIRECT_LIMIT = 8 * 1024 * 1024


def _root(session_id):
    if not session_id or session_id in {".", ".."} or any(c in session_id for c in "/\\:\0"):
        raise ValueError("无效的附件会话")
    root = Path(base_paths.get_app_data_dir()).resolve()
    target = root / "screenshots" / "persisted" / session_id
    if target.resolve() != target:
        raise ValueError("附件目录不能跨符号链接")
    return root


def original(stream, suffix, session_id):
    """Publish exactly the regular file selected by the UI, without copying large data into IPC."""
    info = os.fstat(stream.fileno())
    if not stat.S_ISREG(info.st_mode) or info.st_size >= _DIRECT_LIMIT:
        return None

    def chunks():
        size = 0
        while chunk := stream.read(128 * 1024):
            size += len(chunk)
            if size > info.st_size:
                raise OSError("附件读取期间长度增加")
            yield chunk
        if size != info.st_size:
            raise OSError("附件读取期间长度减少")

    mime = _MIME_MAP.get(suffix.lower(), "image/png")
    return session_repository.persist_image_chunks(chunks(), mime, session_id, _root(session_id))


def encode(raw, suffix):
    if len(raw) >= _DIRECT_LIMIT:
        compressed = compress_image_bytes(raw)
        if compressed is not None:
            return compressed
    mime = _MIME_MAP.get(suffix.lower(), "image/png")
    return f"data:{mime};base64," + base64.b64encode(raw).decode("ascii")


def inline_block(uri, session_id):
    block = {"type": "image_url", "image_url": {"url": uri}}
    try:
        blocks = [block]
        session_repository._persist_vision_image_blocks_impl([{"content": blocks}], session_id, _root(session_id))
        return blocks[0]
    except Exception as exc:
        logger.debug(f"[ImageAttach] 无法发布附件，保留内嵌图片: {exc}")
        return block


def preview_chunks(uri, offset):
    """Legacy gallery data may contain non-ASCII whitespace."""
    return iter_decoded_image(uri, offset, errors="ignore")
