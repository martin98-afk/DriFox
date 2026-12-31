"""原生聊天卡忙时被连续投递多批正文，同一拍末尾读取完整文本。"""

import linecache
import traceback
import tracemalloc
from statistics import median
from time import perf_counter

import pytest

from tools.eol_guard import write_text_keep_eol

pytestmark = pytest.mark.perf


def test_append_long_reply(qtbot):
    from plugins.qt_frontend.widgets.markdown_block_viewer import MarkdownBlockViewer

    viewer = MarkdownBlockViewer()
    qtbot.addWidget(viewer)
    prefix = "开头🦊" + "历史正文" * 62500
    part = "abc123中文 "
    samples = []
    for _ in range(5):
        viewer._md = prefix
        start = perf_counter()
        for _ in range(2048):
            viewer.append_chunk(part)
        result = viewer.get_plain_text()
        samples.append((perf_counter() - start) * 1000)
        assert result == prefix + part * 2048
    viewer.cleanup()
    print(f"append+read median_ms={median(samples):.3f}")


def test_watchdog_stack_cost(tmp_path):
    from plugins.qt_frontend.utils.main_thread_watchdog import _stack_summary

    src = "# 组件源码 1234567890\n" * 25000 + "def sample():\n    yield '原文'\n"
    path = tmp_path / "module.py"
    write_text_keep_eol(path, src)
    ns = {}
    exec(compile(src, str(path), "exec"), ns)
    gen = ns["sample"]()
    next(gen)

    try:
        frozen = []
        for method in (_stack_summary, traceback.extract_stack):
            samples = []
            stack = []
            for _ in range(5):
                linecache.cache.pop(str(path), None)
                start = perf_counter()
                stack = method(gen.gi_frame, 1).format()
                samples.append((perf_counter() - start) * 1000)
            frozen.append(stack)
            linecache.cache.pop(str(path), None)
            tracemalloc.start()
            try:
                assert method(gen.gi_frame, 1).format() == stack
                resident, peak = tracemalloc.get_traced_memory()
            finally:
                tracemalloc.stop()
            print(f"{method.__name__} median_ms={median(samples):.2f} retained={resident} peak={peak}")
        assert frozen[0] == frozen[1]
    finally:
        linecache.cache.pop(str(path), None)
        gen.close()
