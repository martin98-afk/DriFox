"""带有大量笔迹的 4K 截图上持续标注，每次移动后都投递绘制事件。"""

from statistics import median
from time import perf_counter_ns

import pytest
from PyQt5.QtCore import QPointF, Qt
from PyQt5.QtGui import QPixmap
from PyQt5.QtWidgets import QWidget

from plugins.qt_frontend.widgets.image_lightbox import ImageLightbox


pytestmark = pytest.mark.perf


def test_draw_on_marked_screenshot(qapp, qtbot, tmp_path):
    owner = QWidget()
    qtbot.addWidget(owner)
    owner.resize(1200, 800)
    owner.show()
    image = QPixmap(3840, 2160)
    image.fill(Qt.white)
    view = ImageLightbox(image, owner, annotation_dir=tmp_path)
    view.show()
    editor = view.annotations
    editor.toggle.click()
    editor.hint.hide()
    qapp.processEvents()
    for i in range(100):
        start = view.origin + QPointF(20 + i % 5 * 200, 30 + i // 5 * 22)
        editor.press_at(start)
        for j in range(1, 161):
            editor.move_to(start + QPointF(j, j % 12))
        editor.release_at(start + QPointF(161, 0))
    qapp.processEvents()
    assert len(editor.marks) == 100
    samples = []
    pos = view.origin + QPointF(30, 510)
    editor.press_at(pos)
    for j in range(1, 121):
        start = perf_counter_ns()
        editor.move_to(pos + QPointF(3 * j, 4 * (j % 7)))
        qapp.processEvents()
        samples.append((perf_counter_ns() - start) / 1e6)
    editor.release_at(pos + QPointF(361, 25))
    assert len(editor.marks) == 101
    print(f"4K 已有 100 道笔迹，续画 P50 {median(samples):.3f} ms  P95 {sorted(samples)[113]:.3f} ms")
    view.close()


def test_long_chat_gallery(qapp, tmp_path):
    from plugins.qt_frontend.widgets.image_gallery import build_session_gallery
    from tests.perf.test_ui_interactions import _sample
    from tests.widgets.test_image_gallery import _FakeHost, _png

    paths = [_png(tmp_path / f"diagram {i}.png", 0x112233) for i in range(12)]
    text = "这段回复包含中文、English 和数字 0123456789。\n" * 280
    batches = []
    for i in range(1000):
        content = f"{i}. {text}"
        if i % 23 == 0:
            content += f"\n![示意图](<{paths[i % len(paths)]}>)"
        batches.append([{"role": "assistant", "content": content}])
    host = _FakeHost(batches, [], tmp_path)
    image = QPixmap(paths[1])

    def open_gallery():
        gallery, index = build_session_gallery(host, image, paths[1])
        assert len(gallery) == len(paths) and gallery[index].path == paths[1]

    _sample("1000 条长回复中打开会话画廊", open_gallery, qapp, rounds=15)
