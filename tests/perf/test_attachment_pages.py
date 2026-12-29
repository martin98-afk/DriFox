"""输入附件翻页到整页可见的时延与大草稿引用展开。"""

from statistics import median
from time import perf_counter

import pytest
from PyQt5.QtCore import Qt
from PyQt5.QtGui import QImage
from PyQt5.QtWidgets import QHBoxLayout, QWidget

from plugins.qt_frontend.widgets import attachment_preview
from plugins.qt_frontend.widgets.bottom_input_area import AttachmentChip, AttachmentOverflowChip
from plugins.qt_frontend.widgets.conversation.attachment_input_mixin import AttachmentInputMixin

pytestmark = pytest.mark.perf


class _Host(AttachmentInputMixin):
    _MAX_VISIBLE_CHIPS = 6

    def _preview_input_image(self, path):
        pytest.fail("键盘切页误触发了大图")


def test_pager(qapp, qtbot, tmp_path, monkeypatch):
    host = _Host()
    window = host._attach_container = QWidget()
    qtbot.addWidget(window)
    host._attach_layout = QHBoxLayout(window)
    host._attachments = []
    for i in range(12):
        path = str(tmp_path / f"测试图{i}.png")
        src = QImage(1600, 900, QImage.Format_RGB32)
        src.fill(0xFFEDB242 - i * 0x121133)
        assert src.save(path)
        host._attachments.append(path)

    reads = []
    read = attachment_preview.load_preview_image

    def counted(path):
        reads.append(path)
        return read(path)

    monkeypatch.setattr(attachment_preview, "load_preview_image", counted)
    times, shown = [], []
    for i in range(10):
        start = perf_counter()
        if not i:
            host._rebuild_attachment_chips()
        else:
            qtbot.keyClick(window.findChild(AttachmentOverflowChip), Qt.Key.Key_Return)
        qapp.processEvents()
        chips = window.findChildren(AttachmentChip)
        offset = i % 2 * 6
        assert [chip.filepath for chip in chips] == host._attachments[offset : offset + 6]
        while not all(chip._preview is not None and chip._preview.pixmap() for chip in chips):
            assert perf_counter() - start < 5
            qapp.processEvents()
        assert not window.grab().isNull()
        times.append((perf_counter() - start) * 1000)
        turn = getattr(host, "_attachment_turn", None)
        while (turn is not None and turn.isVisible()) or not all(
            chip._preview is not None and chip._preview._opacity == 1 for chip in chips
        ):
            assert perf_counter() - start < 5
            qapp.processEvents()
        assert not window.grab().isNull()
        shown.append((perf_counter() - start) * 1000)
    print(
        f"回访 8 页含抓图，新页就绪中位 {median(times[2:]):.2f} ms，翻页过渡完成 {median(shown[2:]):.2f} ms，解码 {len(reads)} 次"
    )
    assert set(reads) == set(host._attachments)


@pytest.mark.parametrize("n", [12, 1200, 3000])
def test_expand_many_paths(n):
    host = _Host()
    paths = [f"项目/附件-{i}.py" for i in range(n)]
    raw = " ".join(f"[[附件-{i}.py]]" for i in reversed(range(n)))
    times = []
    for _ in range(12):
        start = perf_counter()
        result = host._build_user_text_with_attachments(raw, paths)
        times.append(1000 * (perf_counter() - start))
        assert result == " ".join(reversed(paths))
    print(f"{n} 个中文附件逆序引用构造发送文本，中位 {median(times[2:]):.3f} ms")
