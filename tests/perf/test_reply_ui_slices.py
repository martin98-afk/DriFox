"""比较历史打开与流式收尾中，单次 Qt 回调连续占用主线程的时间。"""

from statistics import median
from time import perf_counter

import pytest
from PyQt5.QtCore import QObject, Qt, pyqtSignal

from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry
from plugins.qt_frontend.widgets.card_viewers import CodeWebViewer
from plugins.qt_frontend.widgets.render.block_render import render_blocks
from plugins.qt_frontend.widgets.render.blocks import RenderCtx
from plugins.qt_frontend.widgets.render.cache import BlockCache

pytestmark = pytest.mark.perf


class _Reply(QObject):
    """沿用网页卡片的任务调度、回执和缓存，单独测量 HTML 生成，不包含网页绘制。"""

    historyTextDone = pyqtSignal(object)
    _defer_history_text = CodeWebViewer._defer_history_text
    _on_history_text_done = CodeWebViewer._on_history_text_done
    _render_v2 = True
    _streaming = False
    _render_seq = 0
    _final_render_seq = -1

    def __init__(self, history, body):
        super().__init__()
        self._is_history = history
        self._final_render_pending = not history
        self.blocks = [{"type": "text", "text": body}]
        self._block_cache = BlockCache()
        self.slices = []
        self.watchdog_restarts = []
        self.result = None
        # PyQt5 自带的存根漏掉了 connect 的第二个参数。保持和生产环境相同的队列连接。
        self.historyTextDone.connect(self._receive, Qt.ConnectionType.QueuedConnection)  # pyright: ignore[reportCallIssue]

    def _receive(self, future):
        start = perf_counter()
        self._on_history_text_done(future)
        self.returned = perf_counter()
        self.slices.append(1000 * (self.returned - start))

    def _arm_render_watchdog(self, restart=False):
        self.watchdog_restarts.append(restart)

    def _v2_render_ctx(self):
        return RenderCtx()

    def _perform_update(self):
        start = perf_counter()
        ctx = self._v2_render_ctx()
        if not self._defer_history_text(self.blocks, ctx):
            self.result = render_blocks(self.blocks, ctx, cache=self._block_cache)
        self.returned = perf_counter()
        self.slices.append(1000 * (self.returned - start))


@pytest.mark.parametrize("history", [True, False], ids=["history", "finish"])
@pytest.mark.parametrize("kind", ["code", "formatted"])
def test_reply_main_thread_slices(qtbot, history, kind):
    # 主窗口加载时已创建插件注册表。此处只计卡片的工作，保留首次高亮开销。
    UIPluginRegistry.get_instance()
    peaks, totals = [], []
    for n in range(0 if history else 10, 9 if history else 19):
        if kind == "code":
            body = "```python\n" + "".join(f"total_{n} += values[{i}] * {i + 1}\n" for i in range(119)) + "```"
        else:
            body = "".join(f"- **第 {i} 项** 使用 `result_{n}` 作为标识。\n" for i in range(160))
        assert len(body) < 12000
        reply = _Reply(history, body)
        started = perf_counter()
        reply._perform_update()
        if reply.result is None:
            qtbot.waitUntil(lambda: reply.result is not None, timeout=10000)
            assert reply.watchdog_restarts == [True]
        totals.append((reply.returned - started) * 1000)
        peaks.append(max(reply.slices))
        assert reply.result == render_blocks(reply.blocks, reply._v2_render_ctx())
        assert not reply.__dict__.get("_history_text_failed")
    print(
        f"{kind} {'历史' if history else '收尾'}  主线程最长回调中位 {median(peaks):.3f} ms  "
        f"最大 {max(peaks):.3f} ms  完成中位 {median(totals):.3f} ms"
    )
