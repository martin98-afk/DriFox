# -*- coding: utf-8 -*-
"""对话前端共享纯函数（OpenAIChatToolWindow 拆分共享层）。"""

from __future__ import annotations

from loguru import logger

def persist_original_attachment(img_path: str, session_id: str) -> dict | None:
    """只将已选中的文件流交给存储端，失败时仍可用 URI 发送。"""
    import os
    import stat

    from ...dependencies import attachments

    try:
        if not stat.S_ISREG(os.stat(img_path).st_mode):
            return None
        with open(img_path, "rb") as stream:
            return attachments.original(stream, os.path.splitext(img_path)[1], session_id)
    except Exception as exc:
        logger.debug(f"[ImageAttach] 附件直接落盘失败，尝试原编码路径: {exc}")
        return None


def _read_attachment(img_path: str):
    """大图直接从文件句柄解码。小图保留必须原样发送的字节。"""
    import os

    from PyQt5.QtCore import QFile, QIODevice
    from PyQt5.QtGui import QImage, QImageReader

    limit = 20 * 1024 * 1024
    with open(img_path, "rb") as stream:
        if os.fstat(stream.fileno()).st_size >= limit:
            # 不带文件名，和 fromData 一样按内容识别图片，不按扩展名选解码器。
            source = QFile()
            if source.open(stream.fileno(), QIODevice.OpenModeFlag.ReadOnly):
                try:
                    return QImageReader(source).read()
                finally:
                    source.close()
        # 兼容不能交给 Qt 的文件描述符及读取过程中变大的文件。
        raw = stream.read()
    return raw if len(raw) < limit else QImage.fromData(raw)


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

    from PyQt5.QtCore import QByteArray, QBuffer, QIODevice, Qt

    _MAX_DOWNSCALE_PX = 2048
    _JPEG_QUALITY = 85

    try:
        img = _read_attachment(img_path)
        if isinstance(img, bytes):
            from ...dependencies import attachments

            return attachments.encode(img, _os.path.splitext(img_path)[1])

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
