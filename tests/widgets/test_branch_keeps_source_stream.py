# -*- coding: utf-8 -*-
"""分支会话不得打断原会话流式输出（统一会话回归）

背景：单视图化后「分支当前对话」直接在唯一视图上调用 _create_branched_session，
而该函数沿用了旧多窗语义，切换前调用 backend.stop_streaming 掐断当前流。
统一会话语义：切走不停止运行中的会话（转后台无头跑完，切回恢复 UI），
只复位本窗口的流式展示状态，并驻留运行中会话的卡片树。
"""

import sys
from unittest.mock import MagicMock

import pytest

pytest.importorskip("PyQt5.QtWidgets")


def _ensure_qapp():
    from PyQt5.QtWidgets import QApplication

    return QApplication.instance() or QApplication(sys.argv)


def _make_win(*, running: bool, streaming: bool):
    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

    win = MagicMock()
    win._is_destroyed = False
    win._is_streaming = streaming
    win._ai_state = "streaming" if streaming else "idle"
    win._current_session_id = "old-sid"
    win._session_switched = False
    win._session_is_running = MagicMock(return_value=running)
    win.backend = MagicMock()
    win.backend.chat_engine = MagicMock()
    win.backend.tool_resources = MagicMock()
    win._batch_cards = []
    win._message_batch = []
    win._virtual_scroll_timer = MagicMock()
    win.title_edit = MagicMock()
    win.node_preview = MagicMock()
    win.input_area = MagicMock()
    win._current_project = "默认项目"
    win._team_run_id = ""
    win._session_dirty = False
    new_session = MagicMock()
    new_session.messages = []
    new_session.session_id = "new-sid"
    new_session.metadata = {}
    win.backend.create_session.return_value = new_session
    return win, new_session


def test_branched_session_keeps_source_stream_running():
    _ensure_qapp()
    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

    win, new_session = _make_win(running=True, streaming=True)
    src = [{"role": "user", "content": "hi"}]

    OpenAIChatToolWindow._create_branched_session(win, src, "分支")

    # 源会话转后台：不得停流、不得清 worker
    win.backend.stop_streaming.assert_not_called()
    win.backend.cleanup_worker.assert_not_called()
    # 只复位本窗口展示态
    win._set_ai_state.assert_called_once_with("idle")
    assert win._is_streaming is False
    win._toggle_send_stop.assert_called_with(False)
    # 运行中会话驻留卡片树，切回零重建
    win._park_or_cache_current_session_cards.assert_called_once()
    win._cache_current_session_cards.assert_not_called()
    # 切换哨兵 + 收旧会话等待浮层
    assert win._session_switched is True
    win._dismiss_pending_overlay_cards.assert_called_once()
    # 深拷贝隔离：源会话后台继续写消息 dict 不得串改分支快照
    assert new_session.messages is not src
    src[0]["content"] = "changed"
    assert new_session.messages[0]["content"] == "hi"


def test_branched_session_idle_source_still_cleans_worker():
    _ensure_qapp()
    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

    win, _ = _make_win(running=False, streaming=False)

    OpenAIChatToolWindow._create_branched_session(win, [{"role": "user", "content": "hi"}], "分支")

    win.backend.stop_streaming.assert_not_called()
    win.backend.cleanup_worker.assert_called_once()


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))
