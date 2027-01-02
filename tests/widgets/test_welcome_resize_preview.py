# -*- coding: utf-8 -*-
"""回归测试：欢迎卡片在窗口 resize 占位模式下隐藏 WebEngine。

背景：主窗口拖拽（``_set_cards_resize_preview_mode``）会给聊天区所有
``MessageCard`` 发 ``set_resize_preview_mode(True)``；旧实现对 welcome 角色
直接 return，欢迎页成为唯一仍在参与每帧重排的 QWebEngineView（其它卡片已
换成静态占位）。欢迎页高度由布局拉伸（``SizePolicy.Ignored``、不接内容
高度信号），因此不能套用普通卡的「占位块定高 + 高度记账」，只需在占位
期间隐藏 viewer，高度交给外层 layout 维持。
"""

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt5.QtWidgets import QApplication, QScrollArea, QVBoxLayout, QWidget  # noqa: E402

from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry  # noqa: E402
from plugins.qt_frontend.widgets.message_card import create_welcome_card  # noqa: E402


@pytest.fixture(scope="module")
def _qt_app():
    app = QApplication.instance() or QApplication([])
    yield app


@pytest.fixture(autouse=True)
def _cleanup_registry(isolated_ui_plugin_registry):
    """每个测试使用独立 registry，不破坏外层共享窗口。"""
    return isolated_ui_plugin_registry


def _hosted_welcome_card(app, width=900, height=700):
    """把欢迎卡片放进模拟 chat 的 QScrollArea（stretch=1 撑满视口）。"""
    card = create_welcome_card(
        parent=None,
        agent_name="DriFox",
        agent_description="",
        recent_sessions=[],
        top_by_count=[],
        mode="sessions",
    )
    card._is_welcome = True

    scroll = QScrollArea()
    scroll.setWidgetResizable(True)
    inner = QWidget()
    lay = QVBoxLayout(inner)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.addWidget(card, 1)
    scroll.setWidget(inner)
    scroll.resize(width, height)
    inner.setFixedWidth(width - 20)
    scroll.show()
    for _ in range(5):
        app.processEvents()
    card.ensure_rendered()
    for _ in range(5):
        app.processEvents()
    return card, scroll


def test_welcome_preview_hides_viewer_and_keeps_height(_qt_app):
    UIPluginRegistry.get_instance().register_welcome_tab("test", "report", "报告", lambda ctx: "")
    card, scroll = _hosted_welcome_card(_qt_app)
    try:
        assert card.viewer is not None, "欢迎卡片 viewer 未创建"
        assert card.viewer.isVisible()
        height_before = card.height()

        card.set_resize_preview_mode(True)
        for _ in range(5):
            _qt_app.processEvents()
        assert card._resize_preview_mode is True
        assert not card.viewer.isVisible(), "resize 占位期欢迎页 WebEngine 未隐藏"
        assert card.height() == height_before, "隐藏 viewer 不应改变卡片高度"
        assert card._welcome_tab_host.isVisible(), "tab 条不应随 viewer 隐藏"

        # 占位期间窗口变矮：卡片高度跟随布局收缩（不用固定占位高度钉死）
        scroll.resize(900, 500)
        for _ in range(8):
            _qt_app.processEvents()
        assert card.height() < height_before

        scroll.resize(900, 700)
        for _ in range(8):
            _qt_app.processEvents()

        card.set_resize_preview_mode(False)
        for _ in range(5):
            _qt_app.processEvents()
        assert card._resize_preview_mode is False
        assert card.viewer.isVisible(), "退出占位后欢迎页未恢复显示"
        assert card._pending_viewer_height is None
    finally:
        card.close()
        scroll.close()


def test_welcome_preview_idempotent_and_no_state_leak_before_render(_qt_app):
    card = create_welcome_card(
        parent=None,
        agent_name="DriFox",
        agent_description="",
        recent_sessions=[],
        top_by_count=[],
        mode="sessions",
    )
    try:
        # 懒渲染前进入占位：不置标志（与普通卡 D1 守卫一致），避免恢复链漏扫
        assert card.viewer is None
        card.set_resize_preview_mode(True)
        assert card._resize_preview_mode is False

        # 退出路径即使再调一次也必须无副作用
        card.set_resize_preview_mode(False)
        assert card._resize_preview_mode is False
    finally:
        card.deleteLater()
