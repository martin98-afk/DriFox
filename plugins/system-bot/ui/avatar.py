"""网页与悬浮窗共用头像素材、眼部范围和原图裁剪。"""

import json
from pathlib import Path

from PyQt5.QtCore import QBuffer, QByteArray, QIODevice, QObject, QPointF, QRectF, QRunnable, Qt, pyqtSignal
from PyQt5.QtGui import QColor, QImage, QImageReader, QPainter, QPainterPath, QPen, QPixmap, QRadialGradient
from PyQt5.QtSvg import QSvgRenderer

WEB = Path(__file__).resolve().parents[1] / "web"
AVATARS = json.loads((WEB / "avatar-motion.json").read_bytes())


def robot(color):
    data = AVATARS["robot"]
    fill = QColor(color if isinstance(color, str) else "")
    paint = fill.name() if fill.isValid() else "#4d6bfe"
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100">'
        f'<path fill-rule="evenodd" d="{data["path"]}" fill="{paint}"/>{data["layers"]}</svg>'
    )
    pixmap = QPixmap(200, 200)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    QSvgRenderer(QByteArray(svg.encode())).render(painter)
    painter.end()
    return pixmap


def _encoded(image, edges, limit):
    """原始照片不进入网页，只发送本地压缩过的副本。Qt 发行包缺 WebP 写支持时使用 PNG。"""
    for edge in edges:
        thumb = image
        if max(image.width(), image.height()) > edge:
            thumb = image.scaled(
                edge, edge, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation
            )
        for fmt, quality in (("webp", 85), ("webp", 65), ("png", -1)):
            data = QByteArray()
            buffer = QBuffer(data)
            if not buffer.open(QIODevice.OpenModeFlag.WriteOnly):
                raise ValueError("无法压缩头像。")
            ok = thumb.save(buffer, fmt, quality)
            buffer.close()
            if ok and data.size() * 4 // 3 + 30 < limit:
                return f"data:image/{fmt};base64," + bytes(data.toBase64()).decode("ascii")
    raise ValueError("图片无法压缩，请换一张试试。")


def read_photo(path):
    if not path.is_file() or path.stat().st_size > 25 * 1024**2:
        raise ValueError("请选择小于 25 MB 的图片。")
    reader = QImageReader(str(path))
    if bytes(reader.format()).lower() not in {b"png", b"jpg", b"jpeg", b"webp", b"gif"}:
        raise ValueError("请选择 PNG、JPEG、WebP 或 GIF 图片。")
    size = reader.size()
    if not size.isValid() or size.width() * size.height() > 64_000_000:
        raise ValueError("图片尺寸异常或过大。")
    reader.setAutoTransform(True)
    if max(size.width(), size.height()) > 640:
        reader.setScaledSize(size.scaled(640, 640, Qt.AspectRatioMode.KeepAspectRatio))
    image = reader.read()
    if image.isNull():
        raise ValueError("图片无法读取，请换一张试试。")
    return _encoded(image, (640, 480, 320, 240, 160, 96, 64), 36000)


class _Result(QObject):
    finished = pyqtSignal(dict)


class PhotoImport(QRunnable):
    def __init__(self, path, ticket):
        super().__init__()
        self.path = path
        self.ticket = ticket
        self.result = _Result()

    def run(self):
        try:
            image = read_photo(self.path)
            result = dict(name=self.path.stem[:80], image=image)
        except (ValueError, OSError, RuntimeError) as exc:
            result = dict(error=str(exc))
        self.result.finished.emit(dict(ticket=self.ticket, **result))


def for_library(avatar):
    data = avatar.get("image")
    if not isinstance(data, str) or not data.startswith("data:image/") or len(data) > 2_000_000:
        raise ValueError("无效的头像图片。")
    image: QImage = framed_photo(data, {**avatar, "crop": "square"}).toImage()
    if image.isNull():
        raise ValueError("图片无法读取。")
    return dict(image=_encoded(image, (160, 128, 96, 64), 36000), thumbnail=_encoded(image, (64, 48, 32, 24), 3000))


def framed_photo(data, avatar):
    source = QPixmap()
    source.loadFromData(QByteArray.fromBase64(data.partition(",")[2].encode()))
    if source.isNull():
        return source

    def clamp(key, low, high, default):
        value = avatar.get(key)
        return max(low, min(high, value)) if isinstance(value, int | float) else default

    size = min(source.width(), source.height()) / clamp("zoom", 1, 4, 1)
    x = (source.width() - size) * clamp("focusX", 0, 1, 0.5)
    y = (source.height() - size) * clamp("focusY", 0, 1, 0.5)
    pixmap = QPixmap(200, 200)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    target = QRectF(0, 0, 200, 200)
    radius = {"rounded": 44, "square": 0}.get(avatar.get("crop"), 100)
    path = QPainterPath()
    path.addRoundedRect(target, radius, radius)
    painter.setClipPath(path)
    painter.drawPixmap(target, source, QRectF(x, y, size, size))
    painter.end()
    return pixmap


def picture(bot, asset, color):
    # 文件名必须在随包清单内。不会将网页传进来的字符串当成本地路径。
    avatar = bot.get("avatar")
    if not isinstance(avatar, dict):
        avatar = {}
    photo = avatar.get("image", "")
    if isinstance(photo, str) and photo.startswith("data:image/") and len(photo) <= 3_000_000:
        pixels = framed_photo(photo, avatar)
        if not pixels.isNull():
            return pixels, None
    if asset in AVATARS["eyes"]:
        pixels = QPixmap(str(WEB / "assets" / "avatars" / asset))
        if not pixels.isNull():
            return pixels, asset
    return robot(color or bot.get("color", "#4d6bfe")), "vector"


def paint_avatar(p, pixels, eyes, blink, gaze):
    """以 100 为基准。闭眼时压缩原眼睛，并用上下缘的原图填补露出部分。"""
    p.translate(-50, -50)
    p.drawPixmap(0, 0, 100, 100, pixels)
    if eyes == "vector":
        p.translate(gaze)
        p.setBrush(QColor("#223354"))
        for cx, cy, w, h, _ in AVATARS["robot"]["eyes"]:
            p.drawRoundedRect(QRectF(cx - w / 2, cy - h * blink / 2, w, h * blink), w / 2, w / 2)
    elif eyes and blink < 1:
        left, right, y, w, h, *other = AVATARS["eyes"][eyes]
        k = pixels.width() / 100
        pad = (1 - blink) * h / 2
        for cx, cy in ((left, y), (right, other[0] if other else y)):
            # 符号眼、眯眼和带妆的角色用扫光，保留原有表情和镜框。
            if eyes in AVATARS["shine"]:
                center = QPointF(cx + (0.5 - blink) * w * 0.55, cy - h * 0.1)
                radius = min(w, h) * 0.64
                shine = QRadialGradient(center, radius)
                shine.setColorAt(0, QColor(255, 255, 255, round(155 * (1 - blink))))
                shine.setColorAt(1, QColor(255, 255, 255, 0))
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(shine)
                p.drawEllipse(center, radius, radius)
                continue
            x, top = cx - w / 2, cy - h / 2
            if screen := AVATARS["screen"].get(eyes):
                # 发光眼睛在深色屏幕内收合，保留角色自己的发光颜色和屏幕边缘。
                p.save()
                p.translate(cx, cy)
                p.scale(w, h)
                red, green, blue = screen
                mask = QRadialGradient(QPointF(), 0.86)
                mask.setColorAt(0.61, QColor(red, green, blue, min(255, round(335 * (1 - blink)))))
                mask.setColorAt(1, QColor(red, green, blue, 0))
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(mask)
                p.drawEllipse(QRectF(-0.86, -0.86, 1.72, 1.72))
                p.restore()
                height = max(2.6, h * blink)
                p.drawPixmap(QRectF(x, cy - height / 2, w, height), pixels, QRectF(x * k, top * k, w * k, h * k))
                continue
            for src, sh, dest, dh in (
                (top, 1, top, pad + 0.5),
                (top + h - 1, 1, top + h - pad - 0.5, pad + 0.5),
                (top, h, top + pad, h * blink),
            ):
                p.drawPixmap(QRectF(x, dest, w, dh), pixels, QRectF(x * k, src * k, w * k, sh * k))
            if blink < 0.28:
                p.setPen(
                    QPen(
                        QColor(37, 26, 43, round(255 * (1 - blink / 0.28))),
                        1.9,
                        Qt.PenStyle.SolidLine,
                        Qt.PenCapStyle.RoundCap,
                    )
                )
                p.drawLine(QPointF(cx - w * 0.33, cy), QPointF(cx + w * 0.33, cy))
