"""相同的聊天内容、带附件的草稿和悬浮提示，计时不作为机器相关的通过条件。"""

from statistics import median
from time import perf_counter_ns

import pytest
from PyQt5.QtCore import QCoreApplication, QEvent
from PyQt5.QtGui import QTextCursor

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
    """十二张 4K PNG。比较从创建图片标签到首帧，以及到全部缩略图就绪。"""
    from PyQt5.QtCore import Qt
    from PyQt5.QtGui import QImage
    from PyQt5.QtWidgets import QHBoxLayout, QWidget

    from plugins.qt_frontend.widgets.bottom_input_area import AttachmentChip

    image = QImage(3840, 2160, QImage.Format_RGB32)
    image.fill(Qt.red)
    first = tmp_path / "0.png"
    assert image.save(str(first))
    data = first.read_bytes()
    paths = [tmp_path / f"{i}.png" for i in range(12)]
    for path in paths[1:]:
        path.write_bytes(data)
    for _ in range(3):
        host = QWidget()
        qtbot.addWidget(host)
        layout = QHBoxLayout(host)
        start = perf_counter_ns()
        chips = [AttachmentChip(str(path), parent=host) for path in paths]
        for chip in chips:
            layout.addWidget(chip)
        host.show()
        qapp.processEvents()
        host.grab()
        frame = perf_counter_ns()
        qtbot.waitUntil(lambda: all(chip._icon_widget.pixmap() is not None for chip in chips), timeout=10000)
        end = perf_counter_ns()
        print(f"12 张 4K PNG 首帧 {(frame - start) / 1e6:.1f} ms  解码完成 {(end - start) / 1e6:.1f} ms")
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
