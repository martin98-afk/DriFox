# -*- coding: utf-8 -*-
"""图像编解码工具（与对话/工作线程解耦，供 store 层复用）。

会话图片投影：``revive_vision_image_refs``（store 层）
需要压缩超大 data URI，直接反向 import workers 会形成 store → workers 的反向依赖。
"""

import base64
import binascii
import hashlib
from collections import OrderedDict
from io import BytesIO
from pathlib import Path
from sys import getsizeof
from threading import Lock
from typing import Any, List, Optional

from loguru import logger

# ── B1：压缩结果 LRU（内容寻址，跨轮/跨 worker 命中）──
# 同一附件的原始字节与内嵌 URI 分开寻址，共享条数和字节预算。
_COMPRESS_CACHE: "OrderedDict[str, str]" = OrderedDict()
# 与历史图片恢复的条数上限对齐，避免六图按相同顺序回放时整批互相驱逐。
_COMPRESS_CACHE_MAX = 32
_COMPRESS_CACHE_BYTES = 12 * 1024 * 1024
_DEFAULT_LIMIT = 5 * 1024 * 1024
_DIGEST_CHUNK = 128 * 1024
_NON_BASE64 = bytes(
    i for i in range(256) if i not in b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/"
)
_COMPRESS_CACHE_LOCK = Lock()


def _data_uri_digest(data_uri: str, *, header: str = "") -> str:
    """data URI 稳定摘要（LRU 键与 revoke 的压缩图判定共用，保证口径一致）。"""
    digest = hashlib.sha1()
    if header:
        digest.update(header.encode("ascii", "ignore"))
    for start in range(0, len(data_uri), _DIGEST_CHUNK):
        digest.update(data_uri[start : start + _DIGEST_CHUNK].encode("ascii", "ignore"))
    return digest.hexdigest()


def iter_decoded_image(url: str, offset: int, *, errors: str = "strict"):
    """按完整四字符组解码。旧数据中的空白或其他非字母表字符不计入组长。"""
    carry = b""
    for start in range(offset, len(url), _DIGEST_CHUNK):
        part = url[start : start + _DIGEST_CHUNK]
        if "=" in part or start + _DIGEST_CHUNK >= len(url):
            # 异常中段填充可能终止解码，不能另起一组。
            yield base64.b64decode(carry + url[start:].encode("ascii", errors))
            return
        if not carry and part.isascii():
            try:
                # binascii 直接借用 ASCII 原串，避免再分配同长度的字节副本。
                decoded = binascii.a2b_base64(part, strict_mode=True)
            except ValueError:
                pass
            else:
                yield decoded
                continue
        block = carry + part.encode("ascii", errors).translate(None, _NON_BASE64)
        end = len(block) - len(block) % 4
        carry = block[end:]
        yield base64.b64decode(block[:end])


def _decoded_digest(url: str, offset: int) -> str:
    """与落盘文件名使用相同的解码和摘要。"""
    digest = hashlib.sha1()
    for chunk in iter_decoded_image(url, offset):
        digest.update(chunk)
    return digest.hexdigest()[:16]


def _compress_bytes(img_bytes: bytes, max_bytes: int, encoded_size: int) -> str:
    from PIL import Image

    with Image.open(BytesIO(img_bytes)) as image:
        orig_w, orig_h = image.size
        scale = min(1.0, max(0.1, (max_bytes / max(len(img_bytes), 1)) ** 0.5 * 0.8))
        image.thumbnail((max(64, int(orig_w * scale)), max(64, int(orig_h * scale))))
        new_w, new_h = image.size
        buf = BytesIO()
        with image.convert("RGB") as rgb:
            rgb.save(buf, "JPEG", quality=85)

    compressed_b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    logger.warning(
        f"[Vision] 图片压缩完成: {orig_w}x{orig_h} → {new_w}x{new_h}, "
        f"base64: {encoded_size} → {len(compressed_b64)} bytes "
        f"({(1 - len(compressed_b64) / encoded_size) * 100:.1f}%)"
    )
    return f"data:image/jpeg;base64,{compressed_b64}"


def _cached(digest: str) -> str | None:
    with _COMPRESS_CACHE_LOCK:
        cached = _COMPRESS_CACHE.get(digest)
        if cached is not None:
            _COMPRESS_CACHE.move_to_end(digest)
        return cached


def _remember(digest: str, compressed: str) -> None:
    if getsizeof(compressed) > _COMPRESS_CACHE_BYTES:
        return
    with _COMPRESS_CACHE_LOCK:
        _COMPRESS_CACHE[digest] = compressed
        _COMPRESS_CACHE.move_to_end(digest)
        while (
            len(_COMPRESS_CACHE) > _COMPRESS_CACHE_MAX
            or sum(map(getsizeof, _COMPRESS_CACHE.values())) > _COMPRESS_CACHE_BYTES
        ):
            _COMPRESS_CACHE.popitem(last=False)


def _batch_jpeg(data_uri: str) -> str:
    """只为多图推理生成副本。空串表示应保留原图，不将大原串放入压缩缓存。"""
    from PIL import Image, ImageOps

    data = base64.b64decode(data_uri.split(",", 1)[1], validate=True)
    with Image.open(BytesIO(data), formats=("PNG", "JPEG")) as image:
        if image.width * image.height > 32_000_000 or image.mode not in ("RGB", "RGBA", "L"):
            return ""
        if getattr(image, "is_animated", False) or "transparency" in image.info:
            return ""
        if image.mode == "RGBA" and image.getextrema()[3][0] != 255:
            return ""
        ImageOps.exif_transpose(image, in_place=True)
        with image.convert("RGB") as rgb:
            rgb.thumbnail((1568, 1568), Image.Resampling.LANCZOS)
            buf = BytesIO()
            rgb.save(buf, "JPEG", quality=82, optimize=True)
    # 节省不足三成时保留原始细节，防止小体积的文字截图反而变大。
    if buf.tell() * 10 > len(data) * 7:
        return ""
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


def compact_batch_image(data_uri: str) -> str:
    """按内容缓存多图请求副本，与用户手动指定的单图压缩预算分开。"""
    if len(data_uri) < 160 * 1024 or not data_uri.startswith(("data:image/png;base64,", "data:image/jpeg;base64,")):
        return data_uri
    key = "batch:" + _data_uri_digest(data_uri)
    cached = _cached(key)
    if cached is None:
        try:
            cached = _batch_jpeg(data_uri)
        except Exception as exc:
            logger.debug("[Vision] 多图缩放失败，保留原图 {}", type(exc).__name__)
            cached = ""
        _remember(key, cached)
    return cached or data_uri


def compress_image_bytes(raw: bytes) -> str | None:
    """附件与历史共用同一编码器。未超限或解码失败时由调用方保留原始 MIME 和字节。"""
    size = ((len(raw) + 2) // 3) * 4
    if size <= _DEFAULT_LIMIT:
        return None
    key = "raw:" + hashlib.sha1(raw).hexdigest()
    cached = _cached(key)
    if cached is not None:
        return cached
    try:
        compressed = _compress_bytes(raw, _DEFAULT_LIMIT, size)
    except Exception as exc:
        logger.warning(f"[Vision] 图片压缩异常: {exc}，返回原始图片")
        return None
    _remember(key, compressed)
    return compressed


def compress_image_payload(mime: str, data: str) -> str | None:
    """工具已分离 MIME 和正文。直接解码 ASCII 字符串，与完整 URI 共用压缩结果。"""
    if len(data) <= _DEFAULT_LIMIT:
        return None
    digest = _data_uri_digest(data, header=f"data:{mime};base64,")
    cached = _cached(digest)
    if cached is not None:
        return cached
    try:
        raw = binascii.a2b_base64(data)
        compressed = _compress_bytes(raw, _DEFAULT_LIMIT, len(data))
    except Exception as exc:
        logger.warning(f"[Vision] 图片压缩异常: {exc}，返回原始图片")
        return None
    _remember(digest, compressed)
    return compressed


def persisted_image_uri(path: Path, mime: str) -> str:
    """超限落盘图直接压缩原始字节。由恢复侧按文件版本缓存，不再驻留一份原图编码。"""
    raw = path.read_bytes()
    if ((len(raw) + 2) // 3) * 4 > _DEFAULT_LIMIT and "," not in mime:
        compressed = compress_image_bytes(raw)
        if compressed is not None:
            return compressed
        return f"data:{mime};base64," + base64.b64encode(raw).decode("ascii")
    return compress_data_uri(f"data:{mime};base64," + base64.b64encode(raw).decode("ascii"))


def _compress_impl(data_uri: str, max_bytes: int) -> str:
    """仅内嵌输入需要解码。"""
    header_end = data_uri.find(",")
    if header_end == -1:
        return data_uri
    try:
        # 复用持久化路径的分组解码规则。避免整段 base64 切片和整段 ASCII 副本并存。
        with BytesIO() as decoded:
            for chunk in iter_decoded_image(data_uri, header_end + 1):
                decoded.write(chunk)
            raw = decoded.getvalue()
        return _compress_bytes(raw, max_bytes, len(data_uri) - header_end - 1)
    except Exception as e:
        logger.warning(f"[Vision] 图片压缩异常: {e}，返回原始图片")
        return data_uri


def compress_data_uri(data_uri: str, max_bytes: int = _DEFAULT_LIMIT) -> str:
    """超过阈值时使用 Pillow 等比缩小并转为 JPEG，解码失败保留原图。

    Args:
        data_uri: 原始 data URI（如 data:image/png;base64,xxx）
        max_bytes: 压缩后 base64 部分的最大字节数（默认 5MB）

    Returns:
        压缩后的 data URI（若原图未超限则原样返回）；同一输入的压缩结果
        经 LRU 缓存（B1），第二轮起直接命中，不再重复解码/缩放/编码。
    """
    # 解析 data URI
    header_end = data_uri.find(",")
    if header_end == -1:
        return data_uri
    # 普通附件直接复用原字符串，避免仅为测长就复制完整图片。
    if len(data_uri) - header_end - 1 <= max_bytes:
        return data_uri

    digest = _data_uri_digest(data_uri)
    if max_bytes != _DEFAULT_LIMIT:
        digest = f"{max_bytes}:{digest}"
    cached = _cached(digest)
    if cached is not None:
        return cached
    compressed = _compress_impl(data_uri, max_bytes)
    if compressed is not data_uri:
        _remember(digest, compressed)
    return compressed


def revoke_vision_blocks(
    messages: List[Any],
    session_id: Any,
    root_dir: Optional[str] = None,
) -> int:
    """[方案 A] 发送后回收：把 data:image 块还原为 image_ref 引用块（就地修改）。

    persist 链（``_persist_vision_image_blocks_impl``）的逆操作的撤销端：
    API 请求结束后 data URI 无需常驻，还原为引用块，下轮 revive 幂等读回。

    还原判定（块特征匹配，不依赖索引对位）：
    - 未压缩图：现算 ``sha1(raw)[:16]`` 反推 persist 文件名，**fpath 存在性
      验证通过才还原**——任何反推错误（如压缩图被 LRU 驱逐后误判）都会因
      文件不存在而放弃还原，保留 data URI，不产生指向失效文件的 image_ref
    - 压缩图：摘要命中压缩 LRU（``compress_data_uri`` 缓存键）→ 保留 data
      URI（压缩缓存最多 32 条、12 MiB）
    - 幂等：image_ref/其他类型块跳过，重复调用零操作

    Args:
        messages: 消息列表（就地修改）
        session_id: 落盘子目录名（persist 时的会话 ID）；str 或候选列表。
            子代理继承历史时原块 session_id 在 revive 后不可得，传候选集合
            逐目录探测（存在性验证兜底，全部不命中则安全降级保留）
        root_dir: 落盘根目录；缺省 get_app_data_dir()（与 revive 读侧同源）

    Returns:
        实际还原的块数
    """
    if root_dir is None:
        from ..dependencies import base_paths  # 与 revive 读侧同源（app_paths）

        root_dir = base_paths.get_app_data_dir()
        if root_dir is None:
            return 0
    sid_list = [str(s or "") for s in (session_id if isinstance(session_id, (list, tuple, set)) else [session_id])]
    base_dirs = [Path(root_dir) / "screenshots" / "persisted" / s for s in sid_list]
    restored = 0
    for msg in messages:
        if not isinstance(msg, dict):
            continue
        content = msg.get("content")
        if not isinstance(content, list):
            continue
        for bi, block in enumerate(content):
            if not isinstance(block, dict) or block.get("type") != "image_url":
                continue
            img = block.get("image_url")
            url = img.get("url") if isinstance(img, dict) else None
            if not isinstance(url, str) or not url.startswith("data:image"):
                continue
            header_end = url.find(",")
            if header_end == -1:
                continue
            # 压缩图保留 data URI（摘要命中压缩 LRU 即认定经过压缩）
            with _COMPRESS_CACHE_LOCK:
                cached = any(":" not in key for key in _COMPRESS_CACHE)
            if cached:
                key = _data_uri_digest(url)
                with _COMPRESS_CACHE_LOCK:
                    if key in _COMPRESS_CACHE:
                        continue
            try:
                digest = _decoded_digest(url, header_end + 1)
            except Exception:  # noqa: BLE001 — 解码失败保留原块
                continue
            meta = url[5:header_end]  # "image/png;base64"，与 persist 写入口径同源
            ext = ".png" if "png" in meta else (".jpg" if "jpeg" in meta or "jpg" in meta else ".bin")
            fpath = None
            for base_dir in base_dirs:
                cand = base_dir / f"{digest}{ext}"
                try:
                    if cand.exists():
                        fpath = cand
                        break
                except OSError:
                    continue
            if fpath is None:
                continue  # 反推失败（含候选目录全不命中）→ 安全降级
            content[bi] = {
                "type": "image_ref",
                "image_ref": {
                    "file": fpath.name,
                    "meta": meta,
                    "session_id": fpath.parent.name,
                },
            }
            restored += 1
    return restored
