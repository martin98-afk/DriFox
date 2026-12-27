# -*- coding: utf-8 -*-
"""T-055：auto-scroll 跟随态门控单元测试。

验证 `_apply_viewer_height` 的 auto-scroll IPC：
- 贴底跟随（viewer._user_reading_inside=False）→ 发；
- 用户卡内上滚阅读（True）→ 不发；
- 用户滚回底部（False）→ 恢复发。
"""

import sys

import pytest
from PyQt5.QtWidgets import QApplication


@pytest.fixture(scope="module")
def _qapp():
    return QApplication.instance() or QApplication(sys.argv)


class _Page:
    def __init__(self):
        self.scripts = []

    def runJavaScript(self, script, callback=None):
        self.scripts.append(script)


class _Viewer:
    def __init__(self):
        self._page = _Page()
        self._user_reading_inside = False
        self._h = 100

    def page(self):
        return self._page

    def height(self):
        return self._h

    def clamp_surface_height(self, h):
        return h

    def sync_body_max_height(self):
        pass


def _make_card():
    from plugins.qt_frontend.widgets.message_card import MessageCard

    card = MessageCard("assistant")
    card.viewer = _Viewer()
    card._streaming = True
    card._last_applied_viewer_height = 0
    card._resize_preview_mode = False
    card._commit_viewer_height = lambda h: None
    return card


def _auto_scroll_calls(card):
    return sum(1 for s in card.viewer._page.scripts if "_autoScrollStreamingBody" in s)


def test_auto_scroll_sent_when_following(_qapp):
    card = _make_card()
    card.viewer._user_reading_inside = False
    card._apply_viewer_height(200)
    assert _auto_scroll_calls(card) == 1


def test_auto_scroll_gated_when_user_reading(_qapp):
    card = _make_card()
    card.viewer._user_reading_inside = True
    card._apply_viewer_height(200)
    assert _auto_scroll_calls(card) == 0


def test_auto_scroll_resumes_after_return_to_bottom(_qapp):
    card = _make_card()
    card.viewer._user_reading_inside = True
    card._apply_viewer_height(200)
    assert _auto_scroll_calls(card) == 0
    card.viewer._user_reading_inside = False
    card._apply_viewer_height(300)
    assert _auto_scroll_calls(card) == 1
