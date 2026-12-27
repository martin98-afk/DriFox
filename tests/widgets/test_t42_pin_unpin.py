# -*- coding: utf-8 -*-
"""T42 占位高度守恒的钉死/解除回归测试。

畸变场景（真机截图）：虚拟滚动批次重建时 `_apply_placeholder_height` 用
``setFixedHeight(H)`` 把卡片钉死（min=max=H）保证容器总高守恒。此后 viewer
高度上报只改 viewer 自身，卡片钉死值不跟随内容；H 与内容实际高度的差被卡片
布局压给仅有的两个可伸缩项（气泡容器 + 页脚栏）——页脚模型胶囊带边框，拉伸
后成竖长条，页脚行本身也被撑到数百像素高。修复：viewer 真实高度到达时解除
钉死，此刻内容自然高度 ≈ H，同一次布局收敛、无可见跳动。
"""

import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))

import pytest
from PyQt5.QtCore import QCoreApplication, QEvent, Qt
from PyQt5.QtWidgets import QVBoxLayout, QWidget

from plugins.qt_frontend.widgets.height_commit_batch import HeightCommitBatch
from plugins.qt_frontend.widgets.message_card import MessageCard

_QWIDGETSIZE_MAX = 16777215


def _make_card(qapp, model_name="glm-5.3-flash", width=860):
    """建一张带 AlignBottom 容器的 assistant 卡（贴近 chat_layout 真实布局）。"""
    container = QWidget()
    lay = QVBoxLayout(container)
    lay.setContentsMargins(6, 6, 6, 6)
    lay.setSpacing(8)
    lay.setAlignment(Qt.AlignBottom)
    card = MessageCard(role="assistant", model_name=model_name)
    card.setFixedWidth(width)
    lay.addWidget(card)
    container.resize(880, 1400)
    container.show()
    qapp.processEvents()
    return container, card


def _close_container(container):
    container.close()
    container.deleteLater()
    QCoreApplication.sendPostedEvents(container, QEvent.DeferredDelete)


def _footer_h(card: MessageCard) -> int:
    return card._footer_bar.geometry().height()


class TestPinStretchRepro:
    """卡片守恒期间保持页脚自然高度。"""

    def test_pinned_card_keeps_footer_natural_height(self, qapp):
        container, card = _make_card(qapp)
        try:
            base_h = _footer_h(card)
            card.pin_layout_height(900)  # 模拟 T42 钉死（回收瞬间实高）
            qapp.processEvents()
            assert card.height() == 900
            assert _footer_h(card) == base_h
        finally:
            _close_container(container)

    def test_unpin_restores_footer(self, qapp):
        container, card = _make_card(qapp)
        try:
            base_h = _footer_h(card)
            card.pin_layout_height(900)
            qapp.processEvents()
            card._unpin_layout_height()
            qapp.processEvents()
            assert _footer_h(card) == base_h
            assert card.minimumHeight() == 0
            assert card.maximumHeight() == _QWIDGETSIZE_MAX
        finally:
            _close_container(container)


class TestUnpinTriggers:
    """viewer 真实高度到达的每条链路都必须解除钉死。"""

    def test_stable_servo_height_unpins_recycled_card(self, qapp, qtbot):
        from plugins.qt_frontend.widgets.servo_view import servo_host_path

        if servo_host_path() is None:
            pytest.skip("需要构建 drifox-servo-host")
        container, card = _make_card(qapp)
        try:
            card.append_text("正文\n\n" * 8)
            card.ensure_rendered()
            view = card.viewer
            qtbot.waitUntil(lambda: view._is_js_ready, timeout=15000)
            card.finish_streaming(history=True)
            qtbot.waitUntil(lambda: view.height() > 100 and view.height() == view._last_reported_target)
            # WebView 先落高，Qt 在下一轮布局更新卡片。用实际落位后的尺寸作基线。
            qtbot.waitUntil(lambda: card.height() == card.sizeHint().height() and card.height() > view.height())
            initial = card.height()
            card.pin_layout_height(initial + 350, initial - view.height())
            qtbot.waitUntil(lambda: not card._layout_height_pinned)
            qtbot.waitUntil(lambda: abs(card.height() - initial) <= 2)
        finally:
            _close_container(container)

    def test_commit_viewer_height_unpins(self, qapp):
        container, card = _make_card(qapp)
        try:
            card.pin_layout_height(900)
            card.viewer = _StubViewer()
            card._streaming = False
            card._commit_viewer_height(500)
            assert card._layout_height_pinned is False
            assert card.maximumHeight() == _QWIDGETSIZE_MAX
            assert card.viewer.height() == 500
        finally:
            _close_container(container)

    def test_cold_viewer_height_report_keeps_tall_placeholder(self, qapp):
        container, card = _make_card(qapp)
        try:
            card.viewer = QWidget(card)
            card.viewer.setFixedHeight(40)
            card.pin_layout_height(1900, content_overhead=100)
            card._update_height(40)
            assert card._layout_height_pinned
            assert card.height() == 1900
            card._update_height(1800)
            assert not card._layout_height_pinned
            assert card.viewer.height() == 1800
        finally:
            _close_container(container)

    def test_confirmed_short_content_releases_tall_placeholder(self, qapp):
        container, card = _make_card(qapp)
        try:
            card.viewer = QWidget(card)
            card.viewer.setFixedHeight(40)
            card.pin_layout_height(1900, content_overhead=100)
            card._update_height(40)
            card._land_collapsed_report()
            assert card._layout_height_pinned
            card._land_collapsed_report()
            assert not card._layout_height_pinned
            assert card.viewer.height() == 40
        finally:
            _close_container(container)

    @pytest.mark.parametrize("already_active", [True, False])
    def test_batch_flush_unpins(self, qapp, already_active, monkeypatch):
        """屏外历史卡的首次高度可晚于首屏提交器的空闲超时。"""
        monkeypatch.delenv("DRIFOX_HEIGHT_COMMIT_BATCH", raising=False)
        from PyQt5.QtWidgets import QScrollArea

        container, card = _make_card(qapp)
        try:
            card.pin_layout_height(900)
            card.viewer = QWidget()
            card.viewer.setFixedHeight(40)

            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setWidget(container)
            scroll.resize(880, 400)
            scroll.show()
            qapp.processEvents()

            batch = HeightCommitBatch(scroll, container, lambda: False)
            if already_active:
                batch.begin()
            card._streaming = False
            card._height_batch = batch
            card._commit_viewer_height(600)
            assert batch.active
            assert card._layout_height_pinned and card.minimumHeight() == 900
            batch.flush()

            assert card._layout_height_pinned is False
            assert card.maximumHeight() == _QWIDGETSIZE_MAX
            assert card.viewer.height() == 600
        finally:
            card._height_batch = None
            _close_container(container)

    def test_unpin_idempotent(self, qapp):
        container, card = _make_card(qapp)
        try:
            card._unpin_layout_height()
            card._unpin_layout_height()  # 重复调用零副作用
            assert card.minimumHeight() == 0
            assert card.maximumHeight() == _QWIDGETSIZE_MAX
        finally:
            _close_container(container)


class TestPinHelper:
    """main_widget._apply_placeholder_height 走 pin_layout_height 打标。"""

    def test_pin_marks_and_fixes(self, qapp):
        container, card = _make_card(qapp)
        try:
            card.pin_layout_height(700)
            assert card._layout_height_pinned is True
            assert card.minimumHeight() == 700
            assert card.maximumHeight() == 700
            qapp.processEvents()
            assert card.height() == 700
            # 解除后恢复内容自适应（钉死标记同时清除）
            card._unpin_layout_height()
            qapp.processEvents()
            assert card._layout_height_pinned is False
            assert card.height() == card.sizeHint().height()
        finally:
            _close_container(container)


class _StubViewer:
    """最小 viewer 桩：_commit_viewer_height 直连路径够用。"""

    def __init__(self, height=40):
        self._height = height
        self.setFixedHeight_calls = []

    @property
    def height(self):
        return lambda: self._height

    @property
    def minimumHeight(self):
        return lambda: self._height

    def setFixedHeight(self, h):
        self.setFixedHeight_calls.append(h)
        self._height = h
