# -*- coding: utf-8 -*-
"""回归：多会话切换后，运行中会话消息卡片页脚的耗时计时与 tps 不得消失。

背景：切走运行中会话 A 驻留卡片树，后台继续流；切回时尾段变化走重建
（``_reconcile_restored_kept_batches`` + ``_resume_session_stream_ui``），
重建路径的 ``finish_streaming(history=True)`` 清掉 ``_elapsed_start_time`` 并
停掉 1s 节拍 → 页脚耗时与 footer_stat（agent_trace tok/s）不再刷新。切回时
须以会话本轮起点恢复计时与刷新节拍。
"""
from __future__ import annotations

import time

import pytest

from tests.ui.test_unified_session_flow import _seed_session, flow  # noqa: F401

pytestmark = pytest.mark.ui


class _FakeWorker:
    def __init__(self, started_mono: float | None, blocks: list):
        self._current_session_messages: list = []
        self._response_content_blocks = blocks
        self._run_started_at = started_mono

    def _get_reasoning_content(self):
        return ""


@pytest.mark.parametrize("worker_age", [None, 2.0], ids=["no-worker-clock", "new-tool-step"])
def test_footer_elapsed_restored_after_switch_back(runtime_stats_ui, flow, worker_age):
    from plugins.qt_frontend.widgets.message_card import MessageCard, _format_elapsed

    mw, backend, engines, qtbot = (flow["mw"], flow["backend"], flow["engines"], flow["qtbot"])
    sa = mw.session_manager.get_current_session()
    sid_a = sa.session_id
    flow["history_sids"].add(sid_a)
    sa.messages = [{"role": "user", "content": "问题 A"}, {"role": "assistant", "content": "回答 A"}]
    mw.history_manager.save_session(messages=sa.messages, title="会话A", session_id=sid_a, project="UI测试项目")
    mw.history_manager.flush()
    mw._display_current_session()
    qtbot.wait(80)
    assert backend.bind_ui_session(sid_a, sa) is not None or backend._ui_session_id == sid_a

    assert backend.send_message_to_engine("hi") is True
    engine_a = engines[sid_a]
    started_at = time.time() - 30.0
    backend.session_runner(sid_a)._run_started_at = started_at
    worker = _FakeWorker(time.monotonic() - worker_age if worker_age else None, [{"type": "text", "text": "第一段"}])
    engine_a.get_current_worker = lambda: worker
    sa.messages.append({"role": "user", "content": "hi"})
    # 真实发送路径（_on_send_clicked）在发起请求时建流式占位卡并起页脚计时
    card = mw._append_assistant_message()
    mw._current_assistant_card = card
    mw._response_start_time = started_at
    card.start_elapsed_tracking()
    card._elapsed_start_time = started_at
    engine_a.emit("content_received", "第一段")
    qtbot.wait(60)
    assert card._elapsed_timer.isActive()

    _seed_session(
        mw,
        "ui-flow-footer-b",
        "会话B",
        [{"role": "user", "content": "问题 B"}, {"role": "assistant", "content": "回答 B"}],
    )
    flow["seeded"].add("ui-flow-footer-b")
    mw._switch_to_session_by_id("ui-flow-footer-b")
    qtbot.wait(80)
    assert sid_a in (mw._kept_session_tabs or {})

    # 切走后另一会话占用了窗口的计时字段，重建卡无法依赖旧计时器。
    mw._response_start_time = time.time()
    card._elapsed_start_time = None
    engine_a.emit("content_received", "后台片段")
    before_restore = int(time.time() - started_at)
    mw._switch_to_session_by_id(sid_a)
    qtbot.wait(150)

    active = mw._current_assistant_card
    assert isinstance(active, MessageCard) and active.role == "assistant"
    assert active._elapsed_start_time is not None, "切回后页脚耗时的计时起点被清掉 → 计时消失"
    assert active._elapsed_start_time == pytest.approx(started_at, abs=0.01, rel=0)
    assert mw._response_start_time == active._elapsed_start_time
    assert active._elapsed_timer.isActive(), "切回后页脚计时节拍没有恢复（tps 刷新也停摆）"
    label = active._footer_stat_labels["runtime-elapsed"]
    assert label is not None and not label.isHidden(), "切回后页脚耗时标签不可见"
    after_restore = int(time.time() - started_at)
    assert label.text() in {_format_elapsed(t) for t in range(before_restore, after_restore + 2)}, label.text()
    previous = label.text()
    qtbot.waitUntil(lambda: label.text() != previous, timeout=2500)
    assert active._elapsed_start_time == started_at
