# -*- coding: utf-8 -*-
"""回归：后台运行中的会话切回前台时的滚动位置恢复。

背景（用户报障）：后台会话流式运行中切回前台，滚动位置不对——
- 切走时在离底阅读（如正在输出的长回复中段），后台继续输出让该消息
  ts_ms/content 变化；旧 `_reading_message_key` 含 ts_ms 与内容 hash，
  切回时 key 失配 → 阅读位置不恢复，视口被拽到底部/停在旧残留值；
- 恢复阅读位置后没有恢复「用户在看历史」意图（away），跳转锁收起后
  流式内容会把视口拽回底部；
- 贴底切走的会话切回时没有滚动收尾，卷轴 value 还停在上一个会话的
  残留值（后台静默时没有高度事件兜底贴底）。

运行： ``python -m pytest tests/ui/test_kept_session_scroll_restore.py -v``
"""

from __future__ import annotations

import pytest

from tests.ui.test_unified_session_flow import _seed_session, flow  # noqa: F401

pytestmark = pytest.mark.ui


class _FakeWorker:
    def __init__(self):
        self._current_session_messages = []
        self._response_content_blocks = []

    def _get_reasoning_content(self):
        return ""


def _long_messages(rounds=10):
    msgs = []
    for i in range(rounds):
        msgs.append({"role": "user", "content": f"第{i}个问题：" + "请说明当前实现。" * 10})
        msgs.append({"role": "assistant", "content": f"第{i}个回答：\n\n" + "这是用于撑开高度的正文。" * 40})
    return msgs


def _start_running_session(flow, sa, sid_a, *, with_placeholder_card=False):
    mw, backend, engines = flow["mw"], flow["backend"], flow["engines"]
    assert backend.bind_ui_session(sid_a, sa) is not None or backend._ui_session_id == sid_a
    assert backend.send_message_to_engine("hi") is True
    engine_a = engines[sid_a]
    worker = _FakeWorker()
    engine_a.get_current_worker = lambda: worker
    worker._current_session_messages = list(sa.messages)
    if with_placeholder_card:
        # 真实发送路径会先建流式占位卡；切回时 _resume_session_stream_ui
        # 复用驻留 active_card，不会再走 _append_assistant_message(scroll=True)。
        mw._current_assistant_card = mw._append_assistant_message(scroll=True)
    return engine_a, worker


def test_reading_position_restored_after_background_stream_growth(flow):
    """离底阅读流式 assistant 批次：后台内容与 ts_ms 更新后切回，阅读位置仍恢复。"""
    mw, backend, svc, engines, qtbot = (flow["mw"], flow["backend"], flow["svc"], flow["engines"], flow["qtbot"])
    sa = mw.session_manager.get_current_session()
    sid_a = sa.session_id
    flow["history_sids"].add(sid_a)
    msgs = _long_messages(10)
    msgs.append({"role": "user", "content": "最后一个问题"})
    msgs.append(
        {
            "role": "assistant",
            "content": "长回复开头。\n\n" + "很长的回复正文。" * 400,
            "timestamp": "2026-12-22 10:00:00",
            "ts_ms": 1766371200000,
            "_partial": True,
        }
    )
    sa.messages = msgs
    mw.history_manager.save_session(messages=sa.messages, title="会话A", session_id=sid_a, project="UI测试项目")
    mw.history_manager.flush()
    mw._display_current_session()
    qtbot.wait(600)

    engine_a, worker = _start_running_session(flow, sa, sid_a)
    qtbot.wait(200)

    from plugins.qt_frontend.widgets.message_card import MessageCard

    last_card = None
    for i in range(mw.chat_layout.count()):
        w = mw.chat_layout.itemAt(i).widget()
        if isinstance(w, MessageCard) and getattr(w, "role", "") == "assistant":
            last_card = w
    # Servo 冷启动时先给出 40 px 的网页占位。等同一条末尾回复排版完成，
    # 再模拟用户滚入正文，避免把占位高度当成可供阅读的文档。
    assert last_card is not None and last_card._message_index == len(msgs) - 1
    qtbot.waitUntil(lambda: last_card.height() > 500, timeout=5000)
    bar = mw.chat_scroll_area.verticalScrollBar()
    y_card = last_card.mapTo(mw.chat_container, last_card.rect().topLeft()).y()
    target = max(0, min(y_card + 100, bar.maximum() - 500))

    # 用户上滚到长回复中段阅读（离底）：等价滚轮上滚（输入时间窗 + 上滚标记）
    mw._mark_user_scroll_input()
    mw._history_wheel_up = True
    bar.setValue(target)
    qtbot.wait(150)
    saved_value = bar.value()
    pos = mw._viewport_reading_position()
    assert pos is not None and pos[0] == last_card._message_index
    batch = mw._message_batch[pos[0]]
    assert batch[0].get("role") == "assistant"
    assert mw._user_intentionally_away_from_bottom is True

    _seed_session(
        mw,
        "ui-kept-scroll-b",
        "会话B",
        [{"role": "user", "content": "问题 B"}, {"role": "assistant", "content": "回答 B"}],
    )
    flow["seeded"].add("ui-kept-scroll-b")
    mw._switch_to_session_by_id("ui-kept-scroll-b")
    qtbot.wait(150)
    assert sid_a in (mw._kept_session_tabs or {})
    assert mw._session_reading_positions.get(sid_a) is not None

    # 后台继续输出：同一条 assistant 消息内容增长、ts_ms 更新（timestamp 不变）
    last_msg = sa.messages[-1]
    last_msg["content"] = last_msg["content"] + "\n\n后台追加内容。" * 100
    last_msg["ts_ms"] = 1766371260000
    sa.bump_messages_version()
    worker._current_session_messages = list(sa.messages)
    worker._response_content_blocks = [{"type": "text", "text": last_msg["content"]}]
    mw.history_manager.save_session(messages=sa.messages, title="会话A", session_id=sid_a, project="UI测试项目")
    mw.history_manager.flush()
    qtbot.wait(100)

    # 切回 A：阅读位置应恢复到保存的锚点（消息批次 + 偏移），且阅读意图延续
    mw._switch_to_session_by_id(sid_a)
    qtbot.wait(500)
    restored = mw._saved_session_reading_position(sid_a)
    assert restored is not None
    r_idx, r_offset = restored
    r_card = mw._batch_cards[r_idx][0]
    expected = max(0, min(r_card.y() - r_offset, bar.maximum()))
    assert abs(bar.value() - expected) <= 50, f"value={bar.value()} expected={expected} saved={saved_value}"
    assert mw._user_intentionally_away_from_bottom is True
    assert mw._should_follow_bottom() is False

    # 流式继续输出也不得把视口拽回底部
    engine_a.emit("content_received", "继续输出" * 100)
    qtbot.wait(500)
    assert bar.maximum() - bar.value() > 500, f"被拽到底部：value={bar.value()} max={bar.maximum()}"
    engine_a.emit("stream_finished", "done")
    qtbot.wait(100)


@pytest.mark.parametrize("background_growth", [False, True], ids=["idle", "stream"])
def test_bottom_follow_calibrated_after_kept_restore(flow, background_growth):
    """贴底切走，后台静默或积累多屏流式正文，切回后都应跟随最新消息。"""
    mw, backend, svc, engines, qtbot = (flow["mw"], flow["backend"], flow["svc"], flow["engines"], flow["qtbot"])
    sa = mw.session_manager.get_current_session()
    sid_a = sa.session_id
    flow["history_sids"].add(sid_a)
    sa.messages = _long_messages(10) + [{"role": "user", "content": "最后的问题"}]
    mw.history_manager.save_session(messages=sa.messages, title="会话A", session_id=sid_a, project="UI测试项目")
    mw.history_manager.flush()
    mw._display_current_session()
    qtbot.wait(500)

    _, worker = _start_running_session(flow, sa, sid_a, with_placeholder_card=True)
    qtbot.wait(200)
    bar = mw.chat_scroll_area.verticalScrollBar()
    old_bottom = mw._landed_bottom_value()
    assert bar.value() == old_bottom

    _seed_session(
        mw,
        "ui-kept-scroll-b2",
        "会话B",
        [{"role": "user", "content": "问题 B"}, {"role": "assistant", "content": "回答 B"}],
    )
    flow["seeded"].add("ui-kept-scroll-b2")
    mw._switch_to_session_by_id("ui-kept-scroll-b2")
    qtbot.wait(150)
    assert sid_a in (mw._kept_session_tabs or {})
    assert mw._session_reading_positions.get(sid_a) is None

    # 后台静默：粘滞窗口与事件驱动窗户都已过期，驻留卡也不再有
    # 「内容刚加载完成」的高度事件兜底（真实静置后的状态）
    mw._ensure_ab_active = False
    mw._bottom_anchor_deadline = 0.0
    mw._bottom_anchor_timer.stop()
    mw._scroll_max_cache = None
    for widget in mw._kept_session_tabs[sid_a].get("widgets") or ():
        try:
            widget._content_just_loaded = False
        except Exception:
            pass

    if background_growth:
        worker._response_content_blocks = [{"type": "text", "text": "后台流式新增正文。\n\n" * 100}]
    mw._switch_to_session_by_id(sid_a)
    if background_growth:
        qtbot.waitUntil(lambda: mw._landed_bottom_value() > old_bottom + 500, timeout=5000)
    qtbot.wait(500)
    assert mw._should_follow_bottom() is True
    assert bar.value() == mw._landed_bottom_value(), (
        f"切回后应贴底：value={bar.value()} landed={mw._landed_bottom_value()}"
    )


def test_kept_restore_replaces_previous_session_cards(flow):
    """历史合并条目直连 _load_session_from_record 切回驻留会话：不得残留上一会话卡片。"""
    from plugins.qt_frontend.widgets.message_search import searchable_message_text

    mw, qtbot = flow["mw"], flow["qtbot"]

    def _layout_texts():
        texts = []
        for i in range(mw.chat_layout.count()):
            item = mw.chat_layout.itemAt(i)
            widget = item.widget() if item is not None else None
            if widget is None or getattr(widget, "_is_welcome", False):
                continue
            source = getattr(widget, "_source_message", None)
            texts.append(searchable_message_text(source) if isinstance(source, dict) else "")
        return texts

    # 会话 B：运行中（切走后驻留）
    _seed_session(
        mw,
        "ui-kept-replace-b",
        "会话B",
        [{"role": "user", "content": "问题 BBB"}, {"role": "assistant", "content": "回答 BBB"}],
    )
    flow["seeded"].add("ui-kept-replace-b")
    mw._switch_to_session_by_id("ui-kept-replace-b")
    qtbot.wait(150)
    sb = mw.session_manager.get_current_session()
    engine_b, _worker = _start_running_session(flow, sb, "ui-kept-replace-b")
    qtbot.wait(150)

    # 会话 A：静态有消息；切到 A 后 B 驻留
    _seed_session(
        mw,
        "ui-kept-replace-a",
        "会话A",
        [{"role": "user", "content": "问题 AAA"}, {"role": "assistant", "content": "回答 AAA"}],
    )
    flow["seeded"].add("ui-kept-replace-a")
    mw._switch_to_session_by_id("ui-kept-replace-a")
    qtbot.wait(250)
    assert "ui-kept-replace-b" in (mw._kept_session_tabs or {})
    assert any("AAA" in text for text in _layout_texts())

    # 历史合并条目点成员 B（_on_team_member_selected → _load_session_from_record）
    mw._on_team_member_selected({"session_id": "ui-kept-replace-b"})
    qtbot.waitUntil(
        lambda: mw._current_session_id == "ui-kept-replace-b" and not mw._loading_session_id,
        timeout=5000,
    )
    qtbot.wait(150)
    texts = _layout_texts()
    assert any("BBB" in text for text in texts), f"应显示 B 的消息: {texts}"
    assert not any("AAA" in text for text in texts), f"切到 B 后仍显示 A 的消息: {texts}"
    try:
        engine_b.emit("stream_finished", "done")
    except Exception:
        pass
    qtbot.wait(100)


@pytest.mark.parametrize("stage", ["history", "placeholder", "queued"])
def test_visible_questions_load_without_scrolling(flow, monkeypatch, stage):
    """两轮都在一屏内。首屏和驻留切回都不能依赖滚动或点击刻度补建第一问。"""
    from tests.ui.test_history_first_paint import _card_state

    mw, qtbot = flow["mw"], flow["qtbot"]
    monkeypatch.setenv("DRIFOX_FIRST_PAINT_BATCHES", "2")
    switch_away = stage != "history"
    sid = "ui-questions-a"
    messages = [
        {"role": "user", "content": "第一问"},
        {"role": "assistant", "content": "第一答"},
        {"role": "user", "content": "第二问"},
        {"role": "assistant", "content": "第二答", "_partial": switch_away},
    ]
    _seed_session(mw, sid, "会话A", messages)
    flow["seeded"].add(sid)
    if switch_away:
        _seed_session(mw, "ui-questions-b", "会话B", messages[:2])
        flow["seeded"].add("ui-questions-b")
    mw._switch_to_session_by_id(sid)
    assert 0 in mw._batch_placeholders
    gate = mw._history_first_paint_gate()
    if switch_away:
        # 分别在仍是占位、已建卡但正文尚未渲染时切走。
        if stage == "queued":
            # 尾批的定时器已经启动。暂停下一批的唤醒，避免在 waitUntil 两次采样之间渲染完。
            with monkeypatch.context() as patch:
                patch.setattr(mw._lazy_batch_timer, "start", lambda delay: None)
                qtbot.waitUntil(lambda: bool(mw._batch_cards[1]))
                assert mw._batch_cards[1][0] in mw._pending_lazy_cards
        session = mw.session_manager.get_current_session()
        engine, _ = _start_running_session(flow, session, sid)
        mw._switch_to_session_by_id("ui-questions-b")
        qtbot.waitUntil(lambda: not mw._virtual_scroll_timer.isActive() and not mw._scroll_sync_timer.isActive())
        assert sid in mw._kept_session_tabs
        mw._switch_to_session_by_id(sid)
        qtbot.waitUntil(lambda: bool(mw._batch_cards[0]), timeout=2000)
    else:
        qtbot.waitUntil(lambda: not gate.is_waiting, timeout=2500)
        assert mw._batch_cards[0], "首屏揭示时第一问仍为空白占位"

    assert mw.chat_scroll_area.verticalScrollBar().maximum() == 0
    viewport = mw.chat_scroll_area.viewport()
    qtbot.waitUntil(lambda: [c["idx"] for c in _card_state(mw, viewport) if c["in_view"]] == [0, 1, 2, 3])
    assert mw._batch_cards[0][0].get_plain_text() == "第一问"
    qtbot.waitUntil(lambda: mw._batch_cards[1][0].viewer is not None, timeout=2000)
    if switch_away:
        engine.emit("stream_finished", "done")
        qtbot.wait(100)


@pytest.mark.parametrize("placeholder", [True, False], ids=["unloaded", "missing-slot"])
def test_switch_back_restores_question_above_live_answer(flow, monkeypatch, placeholder):
    """后台保留流式回答，已回收的同轮提问应随它一起恢复。"""
    from tests.ui.test_history_first_paint import _card_state

    mw, qtbot = flow["mw"], flow["qtbot"]
    sid = "ui-live-answer"
    _seed_session(
        mw,
        sid,
        "会话A",
        [{"role": "user", "content": "正在回答的问题"}, {"role": "assistant", "content": "正在回答", "_partial": True}],
    )
    _seed_session(mw, "ui-other", "会话B", [{"role": "user", "content": "另一会话"}])
    flow["seeded"].update((sid, "ui-other"))
    mw._switch_to_session_by_id(sid)
    qtbot.waitUntil(lambda: not mw._history_first_paint_gate().is_waiting)
    engine, worker = _start_running_session(flow, mw.session_manager.get_current_session(), sid)
    answer = mw._current_assistant_card = mw._batch_cards[1][0]
    # 模拟隐藏页回收，只有正在接收流式事件的回答必须保留。
    if not placeholder:
        # 占位安装失败时只有会话数据和存活回复卡可用于恢复。
        monkeypatch.setattr(mw, "_install_batch_placeholder", lambda *args: False)
    mw._unload_batch(0)
    assert (0 in mw._batch_placeholders) is placeholder
    mw._switch_to_session_by_id("ui-other")
    qtbot.waitUntil(lambda: not mw._virtual_scroll_timer.isActive() and not mw._scroll_sync_timer.isActive())
    assert sid in mw._kept_session_tabs
    worker._response_content_blocks = [{"type": "text", "text": "后台新增"}]
    mw._switch_to_session_by_id(sid)
    assert mw._current_assistant_card is answer
    viewport = mw.chat_scroll_area.viewport()
    qtbot.waitUntil(lambda: [c["idx"] for c in _card_state(mw, viewport) if c["in_view"]] == [0, 1], timeout=2000)
    assert mw._batch_cards[0][0].get_plain_text() == "正在回答的问题"
    engine.emit("content_received", "继续输出")
    qtbot.waitUntil(lambda: "继续输出" in answer.get_plain_text(), timeout=2000)
    engine.emit("stream_finished", "done")
    qtbot.wait(100)
