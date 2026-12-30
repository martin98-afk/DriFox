"""相同的聊天内容、带附件的草稿和悬浮提示，计时不作为机器相关的通过条件。"""

from statistics import median
from time import perf_counter_ns, thread_time_ns

import pytest
from PyQt5.QtCore import QCoreApplication, QEvent, QEventLoop, Qt, QTimer
from PyQt5.QtGui import QTextCursor
from PyQt5.QtTest import QTest

from plugins.qt_frontend.widgets.bottom_input_area import SendableTextEdit
from plugins.qt_frontend.widgets.context_usage_ring import ContextUsageRing
from plugins.qt_frontend.widgets.render.block_render import RenderCtx, _render_text_block

pytestmark = pytest.mark.perf


def _measure(label, action, qapp, rounds=30):
    samples = []
    for i in range(rounds + 3):
        start = perf_counter_ns()
        action(i)
        if i >= 3:
            samples.append((perf_counter_ns() - start) / 1e6)
        qapp.processEvents()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
    print(f"{label} P50 {median(samples):.3f} ms  P95 {sorted(samples)[round(0.95 * (rounds - 1))]:.3f} ms")


@pytest.mark.parametrize("kind", ["混排", "列表"])
def test_markdown_conversion(kind, qapp):
    from benchmarks.bench_scene_fluency import _long_md

    text = _long_md(96000) if kind == "混排" else "".join(f"- 条目 {n} 包含一段普通说明文字。\n" for n in range(1500))
    ctx = RenderCtx()
    expected = _render_text_block(text, ctx, True, 0)
    assert "<ul>" in expected[0]

    def render(_):
        assert _render_text_block(text, ctx, True, 0) == expected

    _measure(kind, render, qapp, 12)


def test_attachment_typing(qapp, qtbot):
    edit = SendableTextEdit()
    qtbot.addWidget(edit)
    edit.resize(680, 64)
    edit.show()
    edit.insert_file_mention("项目.md")
    edit.insertPlainText("正文与日志 0123456789 " * 4 + "\n")
    edit.insertPlainText(("正文与日志 0123456789 " * 4 + "\n") * 4999)
    edit.moveCursor(QTextCursor.End)
    drafts = {}
    edit.draftTextChanged.connect(lambda text: drafts.update(current=text))
    qapp.processEvents()
    before = edit.toPlainText()
    _measure("附件草稿末尾输入", lambda _: edit.insertPlainText("好"), qapp)
    assert drafts["current"] == before + "好" * 33


def test_context_updates(qapp, qtbot):
    ring = ContextUsageRing()
    qtbot.addWidget(ring)
    qtbot.addWidget(ring._tooltip)
    ring.show()

    def update(i):
        breakdown = [{"label": f"类型 {j}", "tokens": 1000 + j + i, "color": "#3988dd"} for j in range(8)]
        used = sum(row["tokens"] for row in breakdown)
        ring.set_usage(40, used, 20000, {"active": True}, used - 123, 123, breakdown, 108)
        ring.set_cache_stats(hit_rate=0.35 + i / 1000)

    update(0)
    ring._show_tooltip()
    qapp.processEvents()
    _measure("悬停期间更新用量及缓存", update, qapp)
    assert ring._tooltip._legend_layout.count() == 8
    ring._tooltip.hide()


def test_drop_images(qtbot, qapp, tmp_path):
    """用实际附件栏显示十二张 4K PNG，翻到第十三张再返回，计入缩略图读取及淡入。"""
    from PyQt5.QtCore import Qt
    from PyQt5.QtGui import QImage
    from PyQt5.QtWidgets import QWidget

    from plugins.qt_frontend.widgets.bottom_input_area import AttachmentChip
    from plugins.qt_frontend.widgets.conversation.attachment_input_mixin import AttachmentInputMixin
    from plugins.qt_frontend.widgets.flow_layout import FlowLayout

    class Tray(AttachmentInputMixin):
        _MAX_VISIBLE_CHIPS = 12

        def _preview_input_image(self, path):
            pass

    image = QImage(3840, 2160, QImage.Format_RGB32)
    image.fill(Qt.red)
    first = tmp_path / "0.png"
    assert image.save(str(first))
    data = first.read_bytes()
    for cycle in range(3):
        paths = [tmp_path / f"{cycle}-{i}.png" for i in range(13)]
        for path in paths:
            path.write_bytes(data)
        tray = Tray()
        tray._attachments = list(map(str, paths))
        host = tray._attach_container = QWidget()
        qtbot.addWidget(host)
        host.resize(740, 220)
        tray._attach_layout = FlowLayout(host)

        def display(action, expected):
            start = perf_counter_ns()
            action()
            qapp.processEvents()
            assert not host.grab().isNull()
            frame = perf_counter_ns()
            chips = host.findChildren(AttachmentChip)
            assert [chip.filepath for chip in chips] == expected
            qtbot.waitUntil(
                lambda: all(chip._preview is not None and chip._preview.pixmap() is not None for chip in chips),
                timeout=10000,
            )
            decoded = perf_counter_ns()
            turn = getattr(tray, "_attachment_turn", None)
            qtbot.waitUntil(
                lambda: (turn is None or turn.isHidden())
                and all(chip._preview is not None and chip._preview._opacity == 1 for chip in chips)
            )
            assert not host.grab().isNull()
            end = perf_counter_ns()
            return tuple(round((t - start) / 1e6, 2) for t in (frame, decoded, end))

        cold = display(tray._rebuild_attachment_chips, tray._attachments[:12])
        display(tray._next_attachment_page, tray._attachments[12:])
        warm = display(tray._next_attachment_page, tray._attachments[:12])
        print(f"12 张 4K PNG 首帧、解码和淡入完成 ms，首次 {cold}，翻页返回 {warm}")
        host.hide()


def test_multi_file_paste(qtbot, qapp, tmp_path):
    from PyQt5.QtCore import QMimeData, QUrl

    edit = SendableTextEdit()
    qtbot.addWidget(edit)
    edit.resize(680, 64)
    edit.show()
    paths = [tmp_path / f"文件{i:03d}.txt" for i in range(80)]
    for path in paths:
        path.touch()
    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(str(path)) for path in paths])
    updates = []
    edit.draftTextChanged.connect(updates.append)
    samples = []
    for _ in range(8):
        edit.clear()
        qapp.processEvents()
        updates.clear()
        start = perf_counter_ns()
        edit.insertFromMimeData(mime)
        samples.append((perf_counter_ns() - start) / 1e6)
        assert updates[-1] == "".join(f"[[{path.name}]] " for path in paths)
    print(f"粘贴 80 个文件 P50 {median(samples):.3f} ms  草稿变化 {len(updates)} 次")


def test_restore_assistant_history(qapp, qtbot, monkeypatch):
    """模拟已注册 1000 个助手，实际按 ↑ 回顾十二条含助手、附件与邮件地址的输入。"""
    from types import SimpleNamespace

    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry

    edit = SendableTextEdit()
    qtbot.addWidget(edit)
    edit.resize(640, 50)
    edit.show()
    qapp.processEvents()
    agents = [dict(name=f"智能体{i:04d}", color="#3366aa") for i in range(1000)]
    provider = SimpleNamespace(list_func=lambda: agents)
    monkeypatch.setattr(UIPluginRegistry.get_instance(), "get_mention_providers", lambda: [provider])
    texts = [f"请问@智能体{i:04d} 参考 [[notes.txt]]，联系 dev@example.org 后补充结果" for i in range(12)]
    edit.load_history([dict(text=raw, attachments=["notes.txt"]) for raw in texts])
    samples = []
    for raw in texts:
        start = perf_counter_ns()
        QTest.keyClick(edit, Qt.Key_Up)
        samples.append((perf_counter_ns() - start) / 1e6)
        qapp.processEvents()
        assert edit.document().toRawText().count("\ufffc") == 2
        assert edit.toPlainText() == raw and edit.textCursor().atEnd()
    print(f"千个助手下恢复一条输入历史 P50 {median(samples):.3f} ms  最慢 {max(samples):.3f} ms")


def test_history_draft_restore_phases(qapp, qtbot):
    """按 ↑ 同步耗时，区分首次输入、相同前缀和整篇替换，避免预热丢掉首次排版。"""
    edit = SendableTextEdit()
    qtbot.addWidget(edit)
    edit.resize(640, 50)
    edit.show()
    qapp.processEvents()
    row = "中文日志🥕 0123456789 abcdefghijklmnopqrstuvwxyz" * 2 + "\n"
    text = row * 5000
    history = [text + "分析", text + "对比", text + "汇总", text.replace("日志", "记录") + "细节"]
    edit.load_history(history)
    for label, expected in zip(("首条", "只改末段 1", "只改末段 2", "整篇不同"), history, strict=True):
        start = perf_counter_ns()
        cpu = thread_time_ns()
        QTest.keyClick(edit, Qt.Key_Up)
        cpu = thread_time_ns() - cpu
        wall = perf_counter_ns() - start
        qapp.processEvents()
        assert edit.toPlainText() == expected
        assert edit.textCursor().atEnd() and edit.cursorRect().intersects(edit.viewport().rect())
        assert not edit.document().isModified() and not edit.document().isUndoAvailable()
        print(f"5000 行 ↑ 恢复 {label}，主线程 CPU {cpu / 1e6:.2f} ms，耗时 {wall / 1e6:.2f} ms", flush=True)


def test_history_draft_layout_completion(qapp, qtbot):
    """单独等待排版收尾，同时记录首帧和事件循环响应间隔，避免只统计按键返回时间。"""
    edit = SendableTextEdit()
    qtbot.addWidget(edit)
    edit.resize(640, 50)
    edit.show()
    qapp.processEvents()
    text = ("中文日志🥕 0123456789 abcdefghijklmnopqrstuvwxyz" * 2 + "\n") * 5000 + "分析"
    edit.load_history([text])
    doc = edit.document()
    loop = QEventLoop()
    pulse = QTimer()
    pulse.setTimerType(Qt.TimerType.PreciseTimer)
    ticks = []

    def sample():
        ticks.append(perf_counter_ns())
        if doc.begin().isVisible() or ticks[-1] - ticks[0] > 5_000_000_000:
            loop.quit()

    pulse.timeout.connect(sample)
    start = perf_counter_ns()
    QTest.keyClick(edit, Qt.Key_Up)
    assert not edit.viewport().grab().isNull()
    ticks.append(perf_counter_ns())
    if not doc.begin().isVisible():
        pulse.start(1)
        loop.exec_()
        pulse.stop()
    assert doc.begin().isVisible() and doc.toPlainText() == text
    assert edit.textCursor().atEnd() and edit.cursorRect().intersects(edit.viewport().rect())
    longest = max((b - a for a, b in zip(ticks, ticks[1:])), default=0)
    print(
        f"5000 行 ↑ 首帧 {(ticks[0] - start) / 1e6:.2f} ms，"
        f"排版完成 {(ticks[-1] - start) / 1e6:.2f} ms，首帧后最大采样间隔 {longest / 1e6:.2f} ms"
    )
