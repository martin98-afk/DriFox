# -*- coding: utf-8 -*-
"""回归测试：用户气泡高度定型后内滚条自锁（高度很低却出现滚动条）。

Bug 复现（fuzz seed=138）
------------------------
1. 隐藏态下宿主缩窄/旧窄宽排版残留 → QTextEdit 文档按窄 viewport 排成高文档
2. 恢复大宽后 viewer 尺寸定型（h=95，按无滚动条宽测量放得下 2 行）
3. 显示时 QTextEdit 先按「有滚动条」占位 6px 再重排 → 视口窄 6px → 多折一行 →
   文档仍高于视口 → 滚动条不再消失（自锁）：气泡 95px 高，文档 3 行 108px 溢出 21px

修复：PlainTextViewer._sync_scrollbar_policy 在高度定型后按 h 同步策略——
h < MAX_HEIGHT 时内容按无滚动条宽测得放得下，强制 AlwaysOff 让 viewport 恢复
全宽重排；仅撞限高才 AsNeeded 内滚。增量路径滚动条可见时回退全量测量。
"""

import os
import random

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt5.QtCore import Qt, QTimer
from PyQt5.QtWidgets import QVBoxLayout, QWidget

from plugins.qt_frontend.widgets.message_card import MessageCard, PlainTextViewer

_WORDS = [
    "你好",
    "hello world",
    "测试消息",
    "🔥emoji👍",
    "https://example.com/long/path?q=1",
    "全角字符ＡＢＣ",
    "line1\nline2",
    "a" * 50,
    "可以，授权你改宿主，之前宿主重构了架构，很多都要调整",
    "可以，授权你改宿主，之前宿主重构了架构，很多都要调整。" * 3,
]


def _flush(qapp, ms=60):
    loop = QTimer()
    loop.setSingleShot(True)
    loop.start(ms)
    while loop.isActive():
        qapp.processEvents()


def _need_height(viewer: PlainTextViewer) -> float:
    doc = viewer.text_edit.document().clone()
    doc.setDefaultFont(viewer.text_edit.document().defaultFont())
    doc.setDocumentMargin(viewer.text_edit.document().documentMargin())
    doc.setPlainText(viewer._text)
    doc.setTextWidth(max(20, viewer.width() - 16))
    return max(40, min(doc.size().height() + 12, viewer.MAX_HEIGHT))


def test_hidden_narrow_layout_no_scrollbar_lock(qapp, monkeypatch):
    """隐藏态窄宽排版残留 → 显示后不得出现滚动条自锁（高度不足 + 内滚条）。"""
    # 用户字号档位（21px）：测试环境默认 16px 下文本折行不同、不复现
    from plugins.qt_frontend.utils import design_tokens

    monkeypatch.setattr(design_tokens, "_cached_font_size_key", "7")
    monkeypatch.setattr(design_tokens, "_cached_font_size_delta", 7)
    monkeypatch.setattr(design_tokens, "_cached_font_size_base", 14)

    rng = random.Random(138)
    host = QWidget()
    host.resize(rng.randint(500, 1100), 600)
    lay = QVBoxLayout(host)
    card = MessageCard(role="user")
    lay.addWidget(card, 0)
    card.sync_width()
    host.show()
    _flush(qapp, 20)

    for _ in range(20):
        op = rng.choice(
            [
                "sync",
                "sync_force",
                "preview_on",
                "preview_off",
                "append",
                "set_text",
                "resize_host",
                "update_height",
                "theme",
                "finish",
                "hide",
                "show",
                "flush",
            ]
        )
        if op == "sync":
            card.sync_width(target_width=rng.randint(320, 1100))
        elif op == "sync_force":
            card.sync_width(force=True, target_width=rng.randint(320, 1100))
        elif op == "preview_on":
            card.set_resize_preview_mode(True)
        elif op == "preview_off":
            card.set_resize_preview_mode(False)
        elif op == "append":
            card.update_content(rng.choice(_WORDS))
        elif op == "set_text":
            card.set_content(rng.choice(_WORDS))
        elif op == "resize_host":
            host.resize(rng.randint(400, 1200), 600)
        elif op == "update_height":
            if card.viewer:
                card.viewer.update_height()
        elif op == "theme":
            if card.viewer:
                card.viewer.refresh_theme()
        elif op == "finish":
            card.finish_streaming()
        elif op == "hide":
            host.hide()
        elif op == "show":
            host.show()
        elif op == "flush":
            _flush(qapp, 15)
        if rng.random() < 0.4:
            _flush(qapp, 12)

    # 用户切回（显示）：气泡必须无滚动条且高度覆盖内容
    if not host.isVisible():
        host.show()
    _flush(qapp, 120)
    viewer = card.viewer
    assert viewer is not None
    sb = viewer.text_edit.verticalScrollBar()
    assert sb.maximum() == 0 and not sb.isVisible(), (
        f"气泡高度 {viewer.height()}px 出现内滚条（sbMax={sb.maximum()}）——滚动条占位自锁"
    )
    need = _need_height(viewer)
    assert viewer.height() >= need - 1, f"气泡高度 {viewer.height()}px 低于内容需求 {need:.0f}px（文字被裁）"

    host.hide()
    card.cleanup()
    host.deleteLater()


def test_real_tall_content_keeps_inner_scrollbar(qapp):
    """真超长内容（撞 MAX_HEIGHT）仍须保留内滚条，不被 AlwaysOff 误伤。"""
    host = QWidget()
    host.resize(900, 600)
    lay = QVBoxLayout(host)
    card = MessageCard(role="user")
    lay.addWidget(card, 0)
    card.sync_width(target_width=900)
    host.show()
    _flush(qapp, 20)

    card.set_content("长" * 4000)
    # 真实链路：_add_chat_widget → sync_width(force=True) 注入宽度上限
    card.sync_width(force=True, target_width=900)
    _flush(qapp, 120)
    viewer = card.viewer
    assert viewer.height() == PlainTextViewer.MAX_HEIGHT
    sb = viewer.text_edit.verticalScrollBar()
    assert sb.maximum() > 0, "超长内容应可内部滚动"
    assert viewer.text_edit.verticalScrollBarPolicy() == Qt.ScrollBarAsNeeded, "撞限高应恢复 AsNeeded 策略"

    host.hide()
    card.cleanup()
    host.deleteLater()
