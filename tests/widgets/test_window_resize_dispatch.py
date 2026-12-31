"""主窗逐帧缩放与分栏独立调整的几何分发。"""

from unittest.mock import patch

from PyQt5.QtCore import QEvent, QObject

from plugins.qt_frontend.widgets import tab_manager_window
from tests.widgets.test_tab_manager_resize_throttle import window  # noqa: F401


class _ResizeTrace(QObject):
    def __init__(self):
        super().__init__()
        self.widths = []

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Resize:
            self.widths.append(event.size().width())
        return False


def test_window_controls_follow_once_without_full_width_titlebar(window):
    title = window.titleBar
    trace = _ResizeTrace()
    title.installEventFilter(trace)
    with patch.object(window, "_sync_window_controls_geometry", wraps=window._sync_window_controls_geometry) as sync:
        for width, height in ((1280, 800), (1280, 720), (1120, 720), (1120, 780)):
            sync.reset_mock()
            trace.widths.clear()
            window.resize(width, height)
            sync.assert_called_once()
            assert width not in trace.widths
            if tab_manager_window._IS_MAC and title.sidebar_pages:
                button = title._workbench_btn
                assert button.x() + button.width() == width - 10
                assert title.width() == window._tab_panel.width()
            else:
                assert title.x() + title.width() == width


def test_height_only_keeps_chat_margins_without_recalculating(window, monkeypatch):
    monkeypatch.setattr(tab_manager_window, "_current_chat_width", lambda: 820)
    window.resize(1400, 720)
    layout = window._chat_wrapper_layout
    margin = layout.contentsMargins().left()
    assert margin > 0
    with patch.object(window, "_sync_chat_wrapper_width", wraps=window._sync_chat_wrapper_width) as sync:
        window.resize(1400, 800)
        sync.assert_not_called()
        assert layout.contentsMargins().left() == margin
        window.resize(1440, 800)
        assert sync.called
        assert layout.contentsMargins().left() == margin + 20


def test_splitter_still_syncs_controls_inside_resize_burst(window):
    window.resize(1280, 750)
    left, middle, *right = window._splitter.sizes()
    with patch.object(window, "_sync_window_controls_geometry", wraps=window._sync_window_controls_geometry) as sync:
        window._splitter.setSizes([left + 20, middle - 20, *right])
        assert sync.called
        assert window._splitter.sizes()[0] == left + 20
        if tab_manager_window._IS_MAC and window.titleBar.sidebar_pages:
            assert window.titleBar.width() == window._tab_panel.width()


def test_odd_width_never_reflows_capped_chat(window, monkeypatch):
    monkeypatch.setattr(tab_manager_window, "_current_chat_width", lambda: 820)
    window.resize(1400, 720)
    stack = window._content_stack
    trace = _ResizeTrace()
    stack.installEventFilter(trace)
    for dx in (*range(1, 21), *range(19, -1, -1)):
        window.resize(1400 + dx, 720)
        assert abs(stack.geometry().center().x() - window._chat_wrapper.rect().center().x()) <= 1
        assert stack.width() == 820
    assert trace.widths == []
    monkeypatch.setattr(tab_manager_window, "_current_chat_width", lambda: 0)
    window._sync_chat_wrapper_width()
    assert stack.width() == window._chat_wrapper.width()
