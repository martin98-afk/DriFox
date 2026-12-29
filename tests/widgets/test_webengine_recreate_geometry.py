# -*- coding: utf-8 -*-
"""_on_webengine_need_recreate 重建路径：layout 不残留 / 高度 pin / 信号断开。"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

pytest.importorskip("PyQt5.QtWidgets")

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from PyQt5.QtCore import Qt  # noqa: E402
from PyQt5.QtWidgets import QApplication  # noqa: E402

from plugins.qt_frontend.widgets.card_viewers import CodeWebViewer  # noqa: E402
from plugins.qt_frontend.widgets.message_card import MessageCard  # noqa: E402

QApplication.setAttribute(Qt.AA_ShareOpenGLContexts, True)

_QWIDGETSIZE_MAX = 16777215


def _make_card(old_h: int = 800, viewer_h: int = 600):

    card = MessageCard(role="assistant")
    card.setFixedHeight(old_h)
    try:
        old = CodeWebViewer(card)
    except Exception as e:  # noqa: BLE001 - 无 WebEngine 环境直接跳过
        pytest.skip(f"CodeWebViewer 不可用: {e}")
    old.setFixedHeight(viewer_h)
    old._markdown_text = ""  # 跳过重建后的补渲
    card._viewer_layout.addWidget(old)
    card.viewer = old
    card._connect_viewer_signals()
    card._lazy_rendered = True
    return card, old


def test_recreate_removes_old_layout_item_and_pins_height():
    """重建后 layout 只有新 viewer（无 +1 残留），卡片高度不塌陷。"""
    card, old = _make_card()
    try:
        from plugins.qt_frontend.widgets.history_span import HistoryCardCover

        cover = HistoryCardCover(card)
        cover.attach_viewer(old)
        count_before = card._viewer_layout.count()
        height_before = card.height()
        assert count_before >= 1

        original_page = old.page()
        card._on_webengine_need_recreate()

        # 重建会清空正文区（含初始 QLabel 占位）后只放新 viewer：
        # 关键是旧 viewer 不残留，且不出现「两个 viewer」的 +1 残留。
        assert card._viewer_layout.count() == 1
        assert card._viewer_layout.itemAt(0).widget() is card.viewer
        assert card.viewer is not old
        assert card.viewer.page()._history_cover is cover
        original_page.javaScriptConsoleMessage(0, f"pywebview_history_painted:{cover.token}", 1, "")
        assert not cover.isHidden()
        page = card.viewer.page()
        page.javaScriptConsoleMessage(0, f"pywebview_history_painted:{cover.token}", 1, "")
        if cover._web_surface is not None:
            # 正文合成时保留底下的摘录；旧页面的延迟回执不能把新页面的摘录摘掉。
            assert not cover.isHidden() and cover._web_surface.testAttribute(Qt.WA_AlwaysStackOnTop)
            original_page.javaScriptConsoleMessage(0, f"pywebview_history_presented:{cover.token}", 1, "")
            assert not cover.isHidden()
            page.javaScriptConsoleMessage(0, f"pywebview_history_presented:{cover.token}", 1, "")
        assert cover.isHidden()
        assert "_history_cover" not in page.__dict__
        assert count_before == 2  # QLabel 占位 + 旧 viewer
        assert abs(card.height() - height_before) < 2, (
            f"重建瞬间高度塌陷：{height_before} → {card.height()}"
        )
        assert card._layout_height_pinned is True
    finally:
        card.deleteLater()


def test_recreate_pins_then_unpins_on_real_height():
    """pin 在首个真实高度到达时解除，恢复自适应（非永久固定）。"""
    card, _old = _make_card()
    try:
        card._on_webengine_need_recreate()
        assert card._layout_height_pinned is True

        card._commit_viewer_height(900)

        assert card._layout_height_pinned is False
        assert card.minimumHeight() == 0
        assert card.maximumHeight() == _QWIDGETSIZE_MAX
    finally:
        card.deleteLater()


def test_recreate_disconnects_old_viewer_signals():
    """销毁旧 viewer 前必须先断信号，旧信号不得再打到卡片/新 viewer。"""
    card, old = _make_card()
    try:
        assert old.receivers(old.contentHeightChanged) > 0

        card._on_webengine_need_recreate()

        assert old.receivers(old.contentHeightChanged) == 0
        assert old.receivers(old.needRecreate) == 0
        assert card.viewer.receivers(card.viewer.contentHeightChanged) > 0
    finally:
        card.deleteLater()


@pytest.mark.parametrize("old_pixels", [False, True])
def test_history_timeout_waits_for_matching_pixels(qtbot, monkeypatch, old_pixels):
    from PyQt5.QtGui import QImage

    from plugins.qt_frontend.widgets.history_span import HistoryCardCover
    from plugins.qt_frontend.widgets.servo_view import ServoView

    card, viewer = _make_card()
    qtbot.addWidget(card)
    cover = HistoryCardCover(card)
    cover.attach_viewer(viewer)
    page = viewer.page()
    if cover._web_surface is not None or not isinstance(viewer, ServoView):
        pytest.skip("仅验证共享像素通道")
    scripts = []
    monkeypatch.setattr(page, "runJavaScript", scripts.append)
    monkeypatch.setattr(ServoView, "_present_frame", lambda *args, **kwargs: None)
    cover.stamp_content(viewer, "")
    previous = viewer._history_stamp
    viewer._image = QImage(8, 8, QImage.Format_RGBA8888) if old_pixels else QImage()
    page.javaScriptConsoleMessage(0, f"pywebview_history_painted:{cover.token}", 1, "")
    assert page.__dict__.get("_history_cover") is cover and not cover.isHidden()
    assert viewer._history_stamp != previous and viewer._history_stamp[:3].hex() in scripts[-1]
    viewer._image = QImage(8, 8, QImage.Format_RGBA8888)
    viewer._present_frame(previous, 8, 8)
    assert not cover.isHidden()
    viewer._present_frame(viewer._history_stamp, 8, 8)
    assert viewer._history_frame_verified and cover.isHidden()
    next_cover = HistoryCardCover(card)
    next_cover.attach_viewer(viewer)
    page.javaScriptConsoleMessage(0, f"pywebview_history_painted:{cover.token}", 1, "")
    assert page.__dict__.get("_history_cover") is next_cover
