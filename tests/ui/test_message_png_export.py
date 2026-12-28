"""用 WebEngine 导出的 PNG 校验画面比例、拼接边界和卡片状态。"""

from threading import Event, get_ident

import pytest
from PyQt5.QtCore import QPoint, Qt, QTimer
from PyQt5.QtGui import QContextMenuEvent, QImage
from PyQt5.QtWidgets import QApplication, QFileDialog, QMenu, QWidget

from plugins.qt_frontend.utils.design_tokens import Colors, make_scroll_content_opaque, opaque_surface_color
from plugins.qt_frontend.widgets import card_viewers, message_png_export

pytestmark = pytest.mark.ui


def test_mermaid_right_border_visible_in_card_and_png(qtbot, monkeypatch, tmp_path):
    view = card_viewers.CodeWebViewer()
    qtbot.addWidget(view)
    view.resize(740, 330)
    view.move(-2400, 0)
    view.show()
    js = view._run_js_sync
    qtbot.waitUntil(lambda: view._is_js_ready, timeout=5000)
    js("""
        document.documentElement.classList.add('dfx-full-card');
        document.getElementById('content-placeholder').innerHTML =
            '<div class="mermaid-block" style="border-color:#ff00ff">' +
            '<svg width="300" height="80"></svg></div>';
    """)
    right, y, viewport, scale = js("""(() => {
        const rect = document.querySelector('.mermaid-block').getBoundingClientRect();
        return [rect.right, (rect.top + rect.bottom) / 2, innerWidth, devicePixelRatio];
    })()""")
    assert right < viewport

    results = []
    monkeypatch.setattr(card_viewers, "_show_export_info_bar", lambda _, ok, title, msg: results.append((ok, msg)))
    path = tmp_path / "mermaid.png"
    view._export_as_image(str(path))
    qtbot.waitUntil(lambda: bool(results), timeout=6000)
    assert results == [(True, str(path))]
    image = QImage(str(path))
    assert image.pixelColor(round(right * scale) - 1, round(y * scale)).name() == "#ff00ff"


@pytest.mark.parametrize(("bands", "zoom"), [(1, 1.25), (27, 1.25), (825, 1.25), (29, 1.33)])
def test_message_png_export(qtbot, monkeypatch, tmp_path, bands, zoom):
    # 用固定色带标出每段的头尾，真实 WebEngine 完成布局、滚动和绘制。

    monkeypatch.setattr(card_viewers.CodeWebViewer, "_load_skeleton", lambda self: None)
    chat = QWidget()
    qtbot.addWidget(chat)
    foreground, backdrop = Colors.CARD_BG.format(alpha=255), "#eef3ff"
    make_scroll_content_opaque(chat, foreground, 150, backdrop)
    card = QWidget(chat)
    card._theme = {"bg": "transparent"}
    view = card_viewers.CodeWebViewer(card)
    view.resize(400, 1000 if bands > 27 else 240)
    view.setZoomFactor(zoom)
    chat.move(-2400, 0)
    chat.show()
    card.show()
    view.show()
    colors = [f"#{(0x2468AC + i * 0x10107) & 0xFFFFFF:06x}" for i in range(bands)]
    rows = "".join(f'<div style="height:40px;width:80px;background:{color}"></div>' for color in colors)
    with qtbot.waitSignal(view.loadFinished):
        view.setHtml(
            "<!doctype html><style>html{overflow:hidden}body{margin:0;max-height:160px;overflow-y:scroll}"
            "#tool-content{max-height:0;overflow:hidden;opacity:0}</style>"
            '<div id="tool-section" data-collapsed="true"><div id="tool-content">'
            '<div style="height:500px"></div></div></div>' + rows
        )
    view._run_js_sync("document.body.scrollTop=72")
    geometry = "JSON.stringify([innerWidth,document.body.scrollTop,document.body.clientHeight])"
    before = view._run_js_sync(geometry)
    bounds = view.size(), view.minimumSize(), view.maximumSize(), view.zoomFactor()
    scale = view._run_js_sync("window.devicePixelRatio")
    # Chromium 在非整数缩放下会把各个块的高度量化，累计高度取实际布局值。
    height = view._run_js_sync("document.body.scrollHeight")
    row_rects = view._run_js_sync("""
        Array.from(document.body.children).slice(1).map(el => {
            const r = el.getBoundingClientRect();
            return [r.top + document.body.scrollTop, r.bottom + document.body.scrollTop];
        })
    """)
    path = tmp_path / "message.png"
    results = []
    monkeypatch.setattr(card_viewers, "_show_export_info_bar", lambda _, ok, title, msg: results.append((ok, msg)))

    # 慢速写盘期间，UI 必须仍能处理事件。线程标识可直接检出同步编码回归。
    ui_thread = get_ident()
    writing = Event()
    allow_write = Event()
    write_png = message_png_export._write_png

    def slow_write(image, dest):
        assert get_ident() != ui_thread
        writing.set()
        assert allow_write.wait(5)
        write_png(image, dest)

    monkeypatch.setattr(message_png_export, "_write_png", slow_write)

    def choose_png(accept=True):
        """右键菜单触发导出；原生保存框不归 Qt 管，直接把返回值钉死。

        accept=False 等价于用户在保存框里点取消。
        """
        target = path.as_posix() if accept else ""
        monkeypatch.setattr(
            QFileDialog,
            "getSaveFileName",
            lambda *args, **kwargs: (target, "PNG 图片 (*.png)"),
        )
        pos = QPoint(20, 20)
        QApplication.sendEvent(view, QContextMenuEvent(QContextMenuEvent.Mouse, pos, view.mapToGlobal(pos)))
        qtbot.waitUntil(lambda: isinstance(QApplication.activePopupWidget(), QMenu))
        menu = QApplication.activePopupWidget()
        # 看门狗找到工具子节点即短路，不再读取高度。导出需核对菜单弹出后真实布局未变。
        assert view._run_js_sync("document.body.scrollHeight") == height > 0
        action = next(a for a in menu.actions() if a.text() == "导出")
        qtbot.mouseClick(menu, Qt.LeftButton, pos=menu.actionGeometry(action).center())

    if bands == 27:
        # 取消保存不产生文件；抓帧失败后还原布局，并允许从菜单重试。
        choose_png(accept=False)
        assert not results and not path.exists()
        with monkeypatch.context() as fail:

            def fail_grab(callback):
                raise RuntimeError("抓帧失败")

            fail.setattr(view, "captureFrame", fail_grab)
            choose_png()
            qtbot.waitUntil(lambda: bool(results))
        assert results.pop() == (False, "抓帧失败")
        assert not path.exists()
        assert view._run_js_sync(geometry) == before

    ticks = []
    heartbeat = QTimer(view)
    heartbeat.timeout.connect(lambda: ticks.append(True))
    heartbeat.start(10)
    choose_png()
    qtbot.waitUntil(lambda: writing.is_set() or bool(results), timeout=15000)
    assert not results, results
    if bands > 1:
        assert ticks
    ticks.clear()
    qtbot.waitUntil(lambda: len(ticks) >= 3)
    allow_write.set()
    qtbot.waitUntil(lambda: bool(results))
    heartbeat.stop()
    assert results == [(True, path.as_posix())]
    assert (view.size(), view.minimumSize(), view.maximumSize(), view.zoomFactor()) == bounds
    assert view._run_js_sync(geometry) == before
    image = QImage(str(path))
    assert image.width() == round(view.width() * view.devicePixelRatioF())
    assert image.height() == round(height * scale)
    assert image.pixelColor(round(100 * scale), 0) == opaque_surface_color(foreground, 150, backdrop)
    for (top, bottom), color in zip(row_rects, colors, strict=True):
        for y in (top + 1, bottom - 2):
            assert image.pixelColor(round(78 * scale), round(y * scale)).name() == color
            assert image.pixelColor(round(82 * scale), round(y * scale)).name() != color
