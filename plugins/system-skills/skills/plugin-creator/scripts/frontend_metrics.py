"""只在试运行桌面读取实际像素与布局。数值用于提示可用性，风格取舍由创作者决定。"""

from collections import Counter
from math import hypot

from PyQt5.QtCore import QPoint, Qt
from PyQt5.QtWidgets import QAbstractButton, QAbstractScrollArea


def _luma(pixel):
    def linear(channel):
        v = channel / 255
        return v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4

    return sum(weight * linear((pixel >> shift) & 255) for shift, weight in ((16, 0.2126), (8, 0.7152), (0, 0.0722)))


def _contrast(image, rect, ratio):
    # 从实绘文字区域取最常见底色及前景尾部分位。避开外框和单个噪点。
    x1, y1, x2, y2 = rect
    x2 += x1
    y2 += y1
    samples = Counter(
        image.pixel(int(x * ratio), int(y * ratio)) & 0xFFFFFF
        for y in range(max(y1 + 2, 0), min(y2 - 2, int(image.height() / ratio)), 2)
        for x in range(max(x1 + 3, 0), min(x2 - 3, int(image.width() / ratio)), 2)
    )
    if not samples:
        return 1.0
    base = _luma(samples.most_common(1)[0][0]) + 0.05
    levels = []
    for color, count in samples.items():
        lum = _luma(color) + 0.05
        levels.append((max(base, lum) / min(base, lum), count))
    n = max(3, sum(samples.values()) // 100)
    for contrast, count in sorted(levels, reverse=True):
        n -= count
        if n <= 0:
            return round(contrast, 2)
    return 1.0


def observe(view, image, editor, send, labels):
    def rect(widget):
        point = widget.mapTo(view, QPoint(0, 0))
        return [point.x(), point.y(), widget.width(), widget.height()]

    ratio = image.devicePixelRatio()
    data: dict = {name: rect(w) for name, w in (("editor", editor), ("send", send), ("reply", labels[-1]))}
    data["contrast_estimate"] = [_contrast(image, rect(w), ratio) for w in labels]
    data["font_px"] = min(w.fontInfo().pixelSize() for w in labels)
    data["buttons"] = len([b for b in view.findChildren(QAbstractButton) if b.isVisible()])
    data["small_targets"] = sum(
        min(b.width(), b.height()) < 28 for b in view.findChildren(QAbstractButton) if b.isVisible()
    )
    data["focus"] = editor.focusPolicy() != Qt.FocusPolicy.NoFocus
    data["scroll"] = any(w.isVisible() for w in view.findChildren(QAbstractScrollArea) if w is not editor)
    data["anchors"] = {
        name: rect(w)
        for w in view.findChildren(QAbstractButton)
        if w.isVisible() and (name := w.objectName()) in {"frontExit", "frontNew", "frontStop"}
    }
    return assess(image, data)


def assess(image, data):
    d = data["editor"]
    s = data["send"]
    data["send_gap"] = round(
        hypot(max(d[0] - s[0] - s[2], s[0] - d[0] - d[2], 0), max(d[1] - s[1] - s[3], s[1] - d[1] - d[3], 0))
    )
    pixels = Counter(
        image.pixel(x, y) & 0xF0F0F0 for x in range(0, image.width(), 10) for y in range(0, image.height(), 10)
    )
    data["colors"] = [f"#{c:06x}" for c, _ in pixels.most_common(4)]
    warnings = []
    if min(data["contrast_estimate"]) < 3:
        warnings.append("实绘文字与背景反差可能偏低")
    if data["font_px"] < 13:
        warnings.append("正文字号小")
    if min(s[2:]) < 30:
        warnings.append("发送热区偏小")
    if data["small_targets"]:
        warnings.append("存在不足 28px 的小按钮")
    if data["send_gap"] > 85:
        warnings.append("发送离输入区较远")
    if d[3] < 42 or d[3] > image.height() / image.devicePixelRatio() * 0.35:
        warnings.append("输入区占比异常")
    if not data["focus"]:
        warnings.append("不能键盘聚焦")
    if not data["scroll"]:
        warnings.append("未发现消息滚动区")
    if data["reply"][2] < 250:
        warnings.append("正文区域过窄")
    data["warnings"] = warnings
    return data
