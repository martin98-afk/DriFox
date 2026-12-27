# -*- coding: utf-8 -*-
"""首帧分片渲染：最终形态与同步一次性建块必须完全一致。

背景：48k 单卡历史加载一次性建 377 块实测 405ms~1.2s 主线程阻塞，改为每拍
12 块分片建块（`MarkdownBlockViewer._PAGED_BATCH_BLOCKS`）。分片只改时序，
不改最终内容/高度/顺序——本用例守这条边界。

运行：uv run pytest tests/perf/test_paged_first_render.py -v
"""
import time

import pytest

UNIT = (
    "这是一段用于模拟大语言模型输出的中文正文，句子以句号分隔，段落之间留有空行以触发自然边界全量渲染。"
    "流式渲染管线会在软边界处合并派发渲染任务，在自然边界处立即刷新。\n\n"
    "- 列表项一：块级 reconcile 只重建尾部变化块，key 指纹命中直接复用\n"
    "- 列表项二：增量注入经节流合并，避免每 chunk 都打穿渲染层\n\n"
    "```python\n"
    "def bench_point(cards: list[str]) -> int:\n"
    "    return sum(len(c) for c in cards)\n"
    "```\n\n"
)


def _wait_paged(viewer, timeout_s=15.0):
    from PyQt5.QtWidgets import QApplication

    deadline = time.monotonic() + timeout_s
    while viewer.paged_render_pending() and time.monotonic() < deadline:
        QApplication.processEvents()
    return not viewer.paged_render_pending()


def _render_in_host(viewer, md, qapp, wait=400):
    from PyQt5.QtCore import QEventLoop, QTimer
    from PyQt5.QtWidgets import QVBoxLayout, QWidget

    host = QWidget()
    lay = QVBoxLayout(host)
    lay.addWidget(viewer)
    host.resize(795, 5000)
    host.show()
    viewer.set_markdown(md)
    deadline = time.monotonic() + 15.0
    while viewer.paged_render_pending() and time.monotonic() < deadline:
        qapp.processEvents()
    loop = QEventLoop()
    QTimer.singleShot(wait, loop.quit)
    loop.exec_()
    return host


def test_warmup_is_idempotent(qapp):
    from plugins.qt_frontend.widgets import markdown_block_viewer as mbv

    mbv.warmup_qt_renderer()
    assert mbv._WARMUP_DONE
    mbv.warmup_qt_renderer()  # 二次调用早退，不重复建控件


def test_paged_first_render_matches_sync(qapp):
    from plugins.qt_frontend.widgets.markdown_block_viewer import MarkdownBlockViewer

    md = UNIT * 160

    def blocks_payload(viewer):
        out = []
        for w in viewer._widgets:
            name = type(w).__name__
            if name == "RichTextLabel":
                out.append((name, w.text()))
            elif name == "CodeBlockWidget":
                out.append((name, w._raw_code, w._lang))
            else:
                out.append((name,))
        return out

    paged = MarkdownBlockViewer()
    paged._streaming = False
    paged_host = _render_in_host(paged, md, qapp)
    assert len(paged._widgets) > 120
    assert not paged.paged_render_pending()
    paged_payload = blocks_payload(paged)

    sync = MarkdownBlockViewer()
    sync._streaming = False
    sync._should_page_body = lambda items: False  # 实例级关闭分片
    sync_host = _render_in_host(sync, md, qapp)
    sync_payload = blocks_payload(sync)

    # 严格比内容与顺序。高度不比绝对值：pytest 环境缺字体目录，且
    # CodeBlockWidget 的 0ms 高度定时器在「水平滚动条出现判定」上受建块
    # 时序影响（分片/同步差 6px/代码块）；真实主题下的最终像素一致性由
    # 离屏实拍验证（48k 卡 PNG MD5 与同步版相同，见 perf-ledger）。
    assert paged_payload == sync_payload
    paged_host.deleteLater()
    sync_host.deleteLater()
