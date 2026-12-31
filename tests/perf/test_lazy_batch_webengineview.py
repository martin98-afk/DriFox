"""用实际分批渲染方法验证延迟重试和随配额变化的 LRU 回收。"""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest


@pytest.fixture
def batch(monkeypatch):
    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow
    from plugins.qt_frontend.widgets.servo_view import ServoView
    from tests.main_window_source import method_module

    scheduled = []
    timer = SimpleNamespace(singleShot=lambda ms, slot: scheduled.append((ms, slot)))
    monkeypatch.setattr(method_module("_process_next_lazy_batch"), "QTimer", timer)
    host = SimpleNamespace(
        _extend_jump_scroll_lock=lambda: None,
        _loading_session=False,
        _is_widget_alive=lambda _: True,
        _is_lazy_render_page_active=lambda: True,
        _has_recent_user_scroll_input=lambda: False,
        _rendered_card_count=2,
        _max_rendered_cards=10,
        _effective_max_rendered_cards=lambda: 3,
        _recycle_lru_batches=Mock(),
        _recount_rendered_after_lazy=Mock(),
        _log_render_quota=Mock(),
    )
    host._process_next_lazy_batch = OpenAIChatToolWindow._process_next_lazy_batch.__get__(host)
    host._sync_global_rendered_pages = lambda count: setattr(host, "_rendered_card_count", count)
    card = SimpleNamespace(_lazy_rendered=False, _render_deferred=True, viewer=Mock(spec=ServoView))
    card.ensure_rendered = Mock()
    host._pending_lazy_cards = [card]
    return host, card, scheduled


def test_static_lazy_batch_present(batch):
    """全部延迟的卡片只尝试一次，80ms 后重试。成功渲染后结束调度。"""
    host, card, scheduled = batch
    host._process_next_lazy_batch()
    card.ensure_rendered.assert_called_once_with()
    assert host._pending_lazy_cards == [card]
    assert scheduled == [(80, host._process_next_lazy_batch)]
    card.ensure_rendered.side_effect = lambda: setattr(card, "_lazy_rendered", True)
    _, retry = scheduled.pop()
    retry()
    assert card.ensure_rendered.call_count == 2
    assert host._rendered_card_count == 3
    assert not host._pending_lazy_cards and not scheduled
    host._recycle_lru_batches.assert_not_called()


def test_perf_rendered_cards_bounded(batch):
    """超过动态上限时，即使未触及默认值，也必须异步回收一次。"""
    host, card, scheduled = batch
    host._effective_max_rendered_cards = lambda: 2
    card.ensure_rendered.side_effect = lambda: setattr(card, "_lazy_rendered", True)
    host._process_next_lazy_batch()
    assert host._rendered_card_count == 3
    assert len(scheduled) == 1
    delay, recycle = scheduled[0]
    assert delay == 0
    host._recycle_lru_batches.assert_not_called()
    recycle()
    host._recycle_lru_batches.assert_called_once_with()
