# -*- coding: utf-8 -*-
"""对话前端共享纯函数（OpenAIChatToolWindow 拆分共享层）。"""

from __future__ import annotations

from loguru import logger


def image_path_to_data_uri(img_path: str) -> "str | None":
    """把单个图片路径编码为 data URI，三档分支处理大图。

    - <8MB：直接 base64 编码
    - 8-20MB：强制压缩（与历史图片共用字节编码器）
    - >20MB：QImage 降采样到 2048px JPEG q85

    Returns:
        data URI 字符串（"data:mime;base64,xxx"），或 None（读取/编码失败）。
    """
    import base64 as _base64
    import os as _os

    from PyQt5.QtCore import QByteArray, QBuffer, QFile, QIODevice, Qt
    from PyQt5.QtGui import QImageReader

    _MIME_MAP = {
        ".png": "image/png",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".gif": "image/gif",
        ".webp": "image/webp",
        ".bmp": "image/bmp",
    }
    _MAX_DOWNSCALE_PX = 2048
    _JPEG_QUALITY = 85

    try:
        with open(img_path, "rb") as f:
            raw_size = _os.fstat(f.fileno()).st_size
            if raw_size >= 20 * 1024 * 1024:
                # 不带文件名，和 fromData 一样按内容识别图片，不按扩展名选解码器。
                source = QFile()
                if not source.open(f.fileno(), QIODevice.ReadOnly):
                    raise OSError(source.errorString())
                try:
                    img = QImageReader(source).read()
                finally:
                    source.close()
            else:
                raw_bytes = f.read()
                raw_size = len(raw_bytes)
        ext = _os.path.splitext(img_path)[1].lower()
        mime = _MIME_MAP.get(ext, "image/png")

        # 第一档：<8MB 直读
        if raw_size < 8 * 1024 * 1024:
            b64 = _base64.b64encode(raw_bytes).decode()
            return f"data:{mime};base64,{b64}"

        # 第二档：8-20MB 强制压缩
        if raw_size < 20 * 1024 * 1024:
            from ...dependencies import image_utils

            compressed = image_utils.compress_image_bytes(raw_bytes)
            if compressed is not None:
                logger.info(f"[ImageAttach] 8-20MB 强制压缩: {img_path}")
                return compressed
            return f"data:{mime};base64," + _base64.b64encode(raw_bytes).decode("ascii")

        # 第三档：>20MB QImage 降采样到 2048px JPEG q85
        if img.isNull():
            logger.warning(f"[ImageAttach] QImage 解码失败 {img_path}")
            return None
        orig_w, orig_h = img.width(), img.height()
        scale = min(
            _MAX_DOWNSCALE_PX / max(orig_w, 1),
            _MAX_DOWNSCALE_PX / max(orig_h, 1),
            1.0,
        )
        if scale < 1.0:
            new_w = max(64, int(orig_w * scale))
            new_h = max(64, int(orig_h * scale))
            img = img.scaled(new_w, new_h, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.FastTransformation)
        ba = QByteArray()
        buf = QBuffer(ba)
        buf.open(QIODevice.OpenModeFlag.WriteOnly)
        try:
            if img.save(buf, "JPEG", _JPEG_QUALITY):
                b64 = _base64.b64encode(bytes(ba.data())).decode()
                logger.info(
                    f"[ImageAttach] >20MB 降采样 {orig_w}x{orig_h} → "
                    f"{img.width()}x{img.height()} JPEG q{_JPEG_QUALITY}: {img_path}"
                )
                return f"data:image/jpeg;base64,{b64}"
        finally:
            buf.close()
        logger.warning(f"[ImageAttach] JPEG 编码失败 {img_path}")
        return None
    except Exception as e:
        logger.warning(f"[ImageAttach] 处理图片附件失败 {img_path}: {e}")
        return None
