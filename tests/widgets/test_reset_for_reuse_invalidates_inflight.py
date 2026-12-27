# -*- coding: utf-8 -*-
"""[T18/T11] 回归：reset_for_reuse 必须作废在途异步渲染（跨会话内容污染缺口）。

时序链：
  1. 长消息非流式渲染提交线程池（在途，结果未落地）；
  2. 切会话 → viewer 归还复用（``reset_for_reuse``）；
  3. 旧渲染结果落地 ``_apply_render_result``。

修复前 ``reset_for_reuse`` 不清 ``_render_seq/_render_inflight/_render_pending``：
旧 seq 未过期 → 旧 HTML 快照打到复用后的新卡片（跨会话内容污染）。
修复后：reset 递增 seq + 复位 inflight/pending → 落地时 seq 守卫直接丢弃。
"""

from unittest.mock import MagicMock

from plugins.qt_frontend.widgets import card_viewers as cv
from plugins.qt_frontend.widgets.card_viewers import CodeWebViewer


class _FakeFuture:
    def __init__(self):
        self._cbs = []

    def add_done_callback(self, cb):
        self._cbs.append(cb)

    def result(self):
        return None


class _FakePool:
    """本地假线程池：只登记任务不执行，确定性控制「在途未落地」时序。"""

    def __init__(self):
        self.jobs = []

    def submit(self, fn, snapshot):
        fut = _FakeFuture()
        self.jobs.append((fn, snapshot, fut))
        return fut


def test_reset_for_reuse_invalidates_inflight(monkeypatch):
    """提交不落地 → reset_for_reuse → seq 递增/inflight False/pending None → 旧结果被丢弃。"""
    pool = _FakePool()
    monkeypatch.setattr(cv, "_RENDER_POOL", pool)
    viewer = MagicMock()
    viewer._render_seq = viewer._final_render_seq = viewer._live_probe_gen = 0
    viewer._render_inflight = False
    viewer._is_js_ready = False
    viewer._collect_render_snapshot.return_value = {}

    # 1) 提交不落地：假池只登记不执行，在途状态真实产生
    CodeWebViewer._sequence_render(viewer, "<p>很长的一段消息内容</p>", False)
    assert viewer._render_inflight is True, "FakePool 下提交应处于在途态"
    assert len(pool.jobs) == 1
    old_seq = viewer._render_seq
    assert old_seq >= 1

    # 2) 归还复用：必须作废在途渲染
    CodeWebViewer.reset_for_reuse(viewer)
    assert viewer._render_seq == old_seq + 1, "reset 必须递增 seq 使在途结果过期"
    assert viewer._render_inflight is False, "reset 必须复位在途标志"
    assert viewer._render_pending is None, "reset 必须清空积压快照"

    # 3) 旧任务结果落地：seq 守卫丢弃，不得应用到复用后的新卡
    CodeWebViewer._apply_render_result(viewer, old_seq, "<p>old content</p>")
    assert viewer._last_rendered_html != "<p>old content</p>", "旧渲染结果不得落到新卡片"
    assert viewer._last_rendered_html is None, "落地被丢弃后不应有任何 HTML 应用（reset 清理基线为 None）"
