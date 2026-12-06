"""用 WebEngine 导出的 PNG 校验画面比例、拼接边界和卡片状态。"""

import json
from threading import Event, get_ident

import pytest
from PySide6.QtCore import QPoint, Qt, QTimer
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication, QDialogButtonBox, QFileDialog, QLineEdit, QMenu

from app.widgets import card_viewers, message_png_export

pytestmark = pytest.mark.ui


@pytest.mark.parametrize(("bands", "zoom"), [(1, 1.25), (27, 1.25), (825, 1.25), (29, 1.33)])
def test_message_png_export(qtbot, monkeypatch, tmp_path, bands, zoom):
    # 用固定色带标出每段的头尾，真实 WebEngine 完成布局、滚动和绘制。
    from app.core.infra.webengine_profile import init_shared_web_profile

    init_shared_web_profile(QApplication.instance())
    monkeypatch.setattr(card_viewers.CodeWebViewer, "_load_skeleton", lambda self: None)
    view = card_viewers.CodeWebViewer()
    qtbot.addWidget(view)
    view.resize(400, 1000 if bands > 27 else 240)
    view.setZoomFactor(zoom)
    view.move(-2400, 0)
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
    row_rects = json.loads(view._run_js_sync("""
        JSON.stringify(Array.from(document.body.children).slice(1).map(el => {
            const r = el.getBoundingClientRect();
            return [r.top + document.body.scrollTop, r.bottom + document.body.scrollTop];
        }))
    """))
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

    def choose_png():
        qtbot.mouseClick(view.focusProxy(), Qt.RightButton, pos=QPoint(20, 20))
        qtbot.waitUntil(lambda: isinstance(QApplication.activePopupWidget(), QMenu))
        menu = QApplication.activePopupWidget()
        assert int(view._run_js_sync(view._LIVE_WATCH_PROBE_JS).split("|")[-1]) > 0
        action = next(a for a in menu.actions() if a.text() == "导出")
        qtbot.mouseClick(menu, Qt.LeftButton, pos=menu.actionGeometry(action).center())

        qtbot.waitUntil(lambda: isinstance(QApplication.activeModalWidget(), QFileDialog))
        dialog = QApplication.activeModalWidget()
        assert dialog.isVisible()
        assert int(view._run_js_sync(view._LIVE_WATCH_PROBE_JS).split("|")[-1]) > 0
        dialog.findChild(QLineEdit, "fileNameEdit").setText(path.as_posix())
        save_button = dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.Save)
        return save_button

    if bands == 27:
        # 保存窗口取消后可再次打开；抓帧失败后还原布局，并允许从菜单重试。
        view._export_message()
        QApplication.activeModalWidget().reject()
        assert not results and not path.exists()
        with monkeypatch.context() as fail:

            def fail_grab():
                raise RuntimeError("抓帧失败")

            fail.setattr(view, "_grab_render_widget", fail_grab)
            qtbot.mouseClick(choose_png(), Qt.LeftButton)
            qtbot.waitUntil(lambda: bool(results))
        assert results.pop() == (False, "抓帧失败")
        assert not path.exists()
        assert view._run_js_sync(geometry) == before

    save_button = choose_png()
    ticks = []
    heartbeat = QTimer(view)
    heartbeat.timeout.connect(lambda: ticks.append(True))
    heartbeat.start(10)
    qtbot.mouseClick(save_button, Qt.LeftButton)
    assert not writing.is_set() and not results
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
    for (top, bottom), color in zip(row_rects, colors, strict=True):
        for y in (top + 1, bottom - 2):
            assert image.pixelColor(round(78 * scale), round(y * scale)).name() == color
            assert image.pixelColor(round(82 * scale), round(y * scale)).name() != color
