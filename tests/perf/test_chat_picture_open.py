"""本地图片点击到回到事件循环、收到可用原图的耗时。"""

from statistics import median
from time import perf_counter

import pytest
from PyQt5.QtCore import QUrl
from PyQt5.QtGui import QImage

from plugins.qt_frontend.widgets import message_card


@pytest.mark.perf
def test_open_sent_and_reply_images(qtbot, tmp_path, monkeypatch):
    image = QImage(3840, 2160, QImage.Format.Format_RGB32)
    image.fill(0x398BDD)
    path = tmp_path / "截图 0.png"
    assert image.save(str(path))
    data = path.read_bytes()
    card = message_card.MessageCard("user")
    qtbot.addWidget(card)
    card.show()
    received = []

    def opened(pixmap, parent, gallery_source):
        assert pixmap.size() == image.size()
        received.append(perf_counter())

    monkeypatch.setattr(message_card, "_show_image_preview", opened)
    for source in ("用户", "回复"):
        dispatch, ready = [], []
        for i in range(5):
            item = tmp_path / f"{source} {i}.png"
            item.write_bytes(data)
            url = QUrl.fromLocalFile(str(item)).toString()
            received.clear()
            start = perf_counter()
            if source == "用户":
                card._show_image_dialog(str(item), None)
            else:
                card._on_preview_image(url)
            dispatch.append((perf_counter() - start) * 1000)
            qtbot.waitUntil(lambda: bool(received))
            ready.append((received[0] - start) * 1000)
        print(f"PREVIEW {source} 4K 点击返回、原图就绪 ms {median(dispatch):.2f} {median(ready):.2f}")
