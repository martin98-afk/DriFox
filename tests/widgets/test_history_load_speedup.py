# -*- coding: utf-8 -*-
"""回归测试：历史会话加载的两项提速改动（2026-10-14）

改动 1：懒渲染队列「视口优先」反序
  问题：`_render_message_to_card` 按批号**升序**收集待懒渲染卡片入队，队列
  FIFO 消费（每节拍约 2 张，80ms 节拍）。历史加载后视口 sticky 在**底部**
  （用户看的是最新几条），于是用户盯着的那几张排在 30 张队尾，约 2.4s 后
  才渲染 —— 观感即「内容出来了但卡片一张张慢慢浮现」。
  修复：批次索引反序收集（最新批次先进队），批内卡片顺序保持原样；向上翻
  历史（insert_at_top / 用户已滚离底部）时不反序。

"""

from unittest.mock import MagicMock

import pytest

from plugins.qt_frontend.main_widget import OpenAIChatToolWindow
from tests.main_window_source import method_module


class _FakeCard:
    """MessageCard 轻量替身（过 isinstance + _lazy_rendered 判定）"""

    def __init__(self, lazy_rendered: bool = False):
        self._lazy_rendered = lazy_rendered
        self.show = MagicMock()


@pytest.fixture
def fake_message_card(monkeypatch):
    monkeypatch.setattr(method_module("_render_message_to_card"), "MessageCard", _FakeCard)
    return _FakeCard


@pytest.fixture
def no_qt_timer(monkeypatch):
    """隔离 QTimer.singleShot，收集 (delay, fn) 调用供断言"""
    calls = []
    timer = MagicMock()
    timer.singleShot.side_effect = lambda ms, fn: calls.append((ms, fn))
    monkeypatch.setattr(method_module("_render_message_to_card"), "QTimer", timer)
    return calls


def _make_window(**overrides):
    """构造 _render_message_to_card 收集段 / diff stats 队列可运行的最小实例"""
    win = OpenAIChatToolWindow.__new__(OpenAIChatToolWindow)
    win._is_destroyed = False
    win._pending_lazy_cards = []
    win._lazy_batch_timer_active = False
    win._user_intentionally_away_from_bottom = False
    # _render_message_to_card 前置依赖
    win._get_load_msg_extras_fn = lambda: None
    win._current_session_id_for_extras = lambda: "sid-test"
    win._is_widget_alive = lambda card: True
    win._flush_batch_immediate_renders = MagicMock()
    # cache-hit 分支仍会先算 round_index（前缀和缓存 → 需 _message_batch）
    win._message_batch = []
    win._user_prefix_cache = [0]
    win._get_user_round_index_for_batch_index = lambda *a, **k: 0
    # insert_at_top 分支会 insertWidget 到布局（桩掉避免真 Qt 布局依赖）
    win.chat_layout = MagicMock()
    for key, value in overrides.items():
        setattr(win, key, value)
    return win


def _collect(win, batch_count: int, batch_offset: int = 0, insert_at_top: bool = False):
    """走真实 _render_message_to_card 收集段：batch 全走「已渲染过」cache-hit 分支。

    batch_offset 非零时 _batch_cards 需覆盖全量索引（真实场景即为全表长度），
    窗口前的槽位填 None（未渲染）。
    返回 (pending_lazy_cards, 各批卡片引用列表)。
    """
    cards_by_batch = []
    win._batch_cards = [None] * batch_offset
    batches = []
    for i in range(batch_count):
        card = _FakeCard(lazy_rendered=False)
        cards_by_batch.append(card)
        win._batch_cards.append([card])
        batches.append([{"role": "user", "content": f"b{i}"}])
    win._render_message_to_card(batches, insert_at_top=insert_at_top, batch_offset=batch_offset)
    return win._pending_lazy_cards, cards_by_batch


# ── 改动 1：批次级反序（真实方法） ─────────────────────────


class TestViewportFirstLazyOrder:
    def test_existing_layout_card_is_reused_when_batch_registration_is_missing(self, fake_message_card, no_qt_timer):
        """登记暂缺但原卡仍在布局时，恢复不能再创建同批次卡片。"""
        win = _make_window()
        batch = [{"role": "user", "content": "first question"}]
        existing = _FakeCard(lazy_rendered=True)
        existing.role = "user"
        existing._message_index = 0
        existing._turn_id = None

        layout = MagicMock()
        layout.count.return_value = 1
        layout.itemAt.return_value.widget.return_value = existing
        win.chat_layout = layout
        win._message_batch = [batch]
        win._batch_cards = [None]
        win._batch_placeholders = {}
        win._batch_placeholder_overhead = {}
        win._render_message_to_card([batch])

        assert win._batch_cards == [[existing]]

    def test_reversed_when_viewport_at_bottom(self, fake_message_card, no_qt_timer):
        """视口贴底（默认）→ 最新批次最先入队（可见区第一拍渲染）"""
        win = _make_window()
        pending, cards = _collect(win, 5)
        assert len(pending) == 5
        assert pending[0] is cards[4], "最新批次（索引 4）应最先入队"
        assert pending[-1] is cards[0], "最旧批次最后入队"

    def test_no_reverse_when_user_away_from_bottom(self, fake_message_card, no_qt_timer):
        """用户已滚离底部（上翻历史）→ 顺序保持原样，旧批次优先"""
        win = _make_window(_user_intentionally_away_from_bottom=True)
        pending, cards = _collect(win, 5)
        assert pending[0] is cards[0]
        assert pending[-1] is cards[4]

    def test_no_reverse_on_insert_at_top(self, fake_message_card, no_qt_timer):
        """insert_at_top（向上 prepend 历史批次）→ 顺序保持原样"""
        win = _make_window()
        pending, cards = _collect(win, 5, insert_at_top=True)
        assert pending[0] is cards[0]
        assert pending[-1] is cards[4]

    def test_batch_offset_respected(self, fake_message_card, no_qt_timer):
        """batch_offset 非零（分批加载）→ 只收集窗口内批次，仍反序"""
        win = _make_window()
        pending, cards = _collect(win, 4, batch_offset=2)
        assert len(pending) == 4
        assert pending[0] is cards[3], "窗口内最新批次最先入队"

    def test_already_rendered_cards_excluded(self, fake_message_card, no_qt_timer):
        """已懒渲染的卡片不入队（不影响顺序语义）"""
        win = _make_window()
        win._batch_cards = []
        batches = []
        for i in range(3):
            card = _FakeCard(lazy_rendered=(i == 1))  # 中间批已渲染
            win._batch_cards.append([card])
            batches.append([{"role": "user", "content": f"b{i}"}])
        win._render_message_to_card(batches)
        pending = win._pending_lazy_cards
        assert len(pending) == 2
        assert pending[0] is win._batch_cards[2][0]
        assert pending[1] is win._batch_cards[0][0]


def test_restored_bulk_tool_copies_preserve_plugin_types_and_aliases():
    from types import SimpleNamespace

    from plugins.qt_frontend.widgets.ui_helpers import prepare_history_display

    data = [{"n": 2**90, "path": str(i)} for i in range(300)]
    message = {"role": "tool", "tool_call_id": "bulk", "content": "ok", "arguments": {"rows": data}}
    session = SimpleNamespace(messages=[{"role": "user", "content": "q"}, message], _messages_version=0)
    prepared = prepare_history_display(session, consolidated=True)
    batches = prepared.batches
    assert 1 in batches.bulk_json_batches
    cloned = batches.copy_for_card(batches[1], 1, prepared, session)
    assert cloned == batches[1]
    cloned[0]["arguments"]["rows"][0]["path"] = "edited"
    assert data[0]["path"] == "0"

    # 版本更新后，旧索引里的数据也可能带插件专用类型，必须走保真的复制路径。
    session._messages_version += 1
    data[0]["extra"] = {"set"}
    cloned = batches.copy_for_card(batches[1], 1, prepared, session)
    assert type(cloned[0]["arguments"]["rows"][0]["extra"]) is set
    data[0].pop("extra")
    data.append(data[0])
    prepared = prepare_history_display(session, consolidated=True)
    assert 1 not in prepared.batches.bulk_json_batches
    rows = prepared.batches.copy_for_card(prepared.batches[1], 1, prepared, session)[0]["arguments"]["rows"]
    assert rows[-1] is rows[0] and rows[0] is not data[0]
