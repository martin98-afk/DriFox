"""用 WebEngine 导出的 PNG 校验画面比例、拼接边界和卡片状态。"""

import pytest
from PyQt5.QtCore import QPoint, Qt, QTimer
from PyQt5.QtGui import QImage
from PyQt5.QtWidgets import QFileDialog, QMenu

from app.widgets import card_viewers

pytestmark = pytest.mark.ui


@pytest.mark.parametrize("bands", [1, 27, 825])
def test_message_png_export(qtbot, monkeypatch, tmp_path, bands):
    # 用固定色带标出每段的头尾，真实 WebEngine 完成布局、滚动和绘制。
    from app.core.infra.webengine_profile import init_shared_web_profile
    from PyQt5.QtWidgets import QApplication

    init_shared_web_profile(QApplication.instance())
    monkeypatch.setattr(card_viewers.CodeWebViewer, "_load_skeleton", lambda self: None)
    view = card_viewers.CodeWebViewer()
    qtbot.addWidget(view)
    view.resize(400, 1000 if bands > 27 else 240)
    view.setZoomFactor(1.25)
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
    path = tmp_path / "message.png"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *args: (str(path), "PNG 图片 (*.png)"))
    monkeypatch.setattr(card_viewers, "_show_export_info_bar", lambda *args: None)
    menu_probes = []

    # WebEngine 自己投递的右键事件会占用 Chromium 回调栈。
    # 通过菜单点击重走用户入口，覆盖直接调用 _export_message 跳过的时序。
    def click_export():
        menu = QApplication.activePopupWidget()
        if isinstance(menu, QMenu):
            timer.stop()
            menu_probes.append(view._run_js_sync(view._LIVE_WATCH_PROBE_JS))
            action = next(a for a in menu.actions() if a.text() == "导出")
            qtbot.mouseClick(menu, Qt.LeftButton, pos=menu.actionGeometry(action).center())

    timer = QTimer(view)
    timer.timeout.connect(click_export)
    timer.start(25)
    qtbot.mouseClick(view.focusProxy(), Qt.RightButton, pos=QPoint(20, 20))
    qtbot.waitUntil(path.exists, timeout=10000)

    assert len(menu_probes) == 1 and int(menu_probes[0].split("|")[-1]) > 0
    assert (view.size(), view.minimumSize(), view.maximumSize(), view.zoomFactor()) == bounds
    assert view._run_js_sync(geometry) == before
    image = QImage(str(path))
    assert image.width() == round(view.width() * view.devicePixelRatioF())
    assert image.height() == round(40 * bands * scale)
    for index, color in enumerate(colors):
        for y in (40 * index + 1, 40 * (index + 1) - 2):
            assert image.pixelColor(round(78 * scale), round(y * scale)).name() == color
            assert image.pixelColor(round(82 * scale), round(y * scale)).name() != color
