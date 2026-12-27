"""灵感位批量标注使用实际的试用页、控件树和 Servo DOM。"""

import json
from pathlib import Path
import shutil
import subprocess
import sys
from unittest.mock import Mock

from PyQt5.QtCore import QEvent, QPoint, QPointF, Qt
from PyQt5.QtGui import QMouseEvent, QWheelEvent
from PyQt5.QtWidgets import QApplication, QListWidget, QPushButton, QWidget
import pytest

from plugins.qt_frontend.capabilities import ui_core
from plugins.qt_frontend.widgets.plugin_webview import WebView
from plugins.qt_frontend.widgets.servo_view import servo_host_path
from tests.plugins.test_plugin_hub import hub, studio  # noqa: F401
from tools.eol_guard import write_text_keep_eol as write

pytestmark = pytest.mark.skipif(servo_host_path() is None, reason="需要本地 Servo 宿主")
LEFT = Qt.MouseButton.LeftButton


def _notes(page, qtbot):
    assert page.rpc_create("试做笔记")["ok"]
    track = page._track
    write(
        track.session.work / "first.py",
        """# {"name":"demo-notes","title":"随手记","position":"right"}
from PyQt5.QtWidgets import QWidget,QPushButton,QLineEdit,QVBoxLayout
class PluginPage(QWidget):
    def __init__(self,parent=None):
        super().__init__(parent)
        self.clicked=0
        box=QVBoxLayout(self)
        self.edit=QLineEdit("保密123")
        self.edit.setObjectName("search")
        box.addWidget(self.edit)
        self.buttons=[]
        for i in range(4):
            card=QWidget()
            card.setObjectName("note")
            row=QVBoxLayout(card)
            button=QPushButton("复制")
            button.clicked.connect(self.copied)
            row.addWidget(button)
            self.buttons.append(button)
            box.addWidget(card)
    def copied(self):
        self.clicked+=1
# play
""",
    )
    page._check_previews()
    page.rpc_trial(track.folder.name)
    qtbot.waitUntil(page.trial.feedback.isVisible)
    return page.trial


def _move(marker, point):
    QApplication.sendEvent(
        marker,
        QMouseEvent(
            QEvent.Type.MouseMove,
            QPointF(point),
            Qt.MouseButton.NoButton,
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
        ),
    )


def test_select_same_caption_and_send_complete_batch(studio, qtbot, monkeypatch):
    sender = Mock()
    monkeypatch.setattr(ui_core, "_send_studio", sender)
    panel = _notes(studio.page, qtbot)
    bar, card = panel.feedback, panel.widget
    bar.pin.click()
    marker = bar.overlay

    def pos(w):
        return w.mapTo(card, w.rect().center())

    _move(marker, pos(card.buttons[1]))
    assert marker.hover.rect.center() == pos(card.buttons[1]) and "复制" in marker.hover.name
    qtbot.mouseClick(marker, LEFT, pos=pos(card.buttons[1]))
    assert marker.editor.isVisible() and marker.editor.input.hasFocus()
    marker.editor.input.setText("改成图标" + "，保留快捷键" * 55)
    qtbot.mouseClick(marker, LEFT, pos=pos(card.buttons[3]))
    assert marker.editor.input.text() == ""
    marker.editor.input.setText("隐藏这个")
    qtbot.keyClick(marker.editor.input, Qt.Key.Key_Return)
    assert marker.editor.isHidden() and len(marker.badges()) == 2
    qtbot.mouseClick(marker, LEFT, pos=marker.badges()[1])
    assert marker.editor.input.text() == "隐藏这个"
    marker.editor.input.setText("移到右边")
    marker.editor.save.click()
    qtbot.mouseClick(marker, LEFT, pos=pos(card.edit))
    marker.editor.input.setText("增加清空按钮" + "！" * 120)
    assert card.clicked == 0 and "保密123" not in bar.annotation
    assert len(bar.annotation) > 650
    bar.send.click()
    sender.assert_called_once()
    _, _, prompt, _, context, feedback, interrupted = sender.call_args.args
    assert "改成图标" in prompt
    for payload in (context, feedback):
        assert "增加清空按钮" in payload and "！" * 120 in payload and "保密123" not in payload
        paired = [json.loads(row) for row in payload.splitlines() if row.startswith('{"编号"')]
        assert [row["编号"] for row in paired] == [1, 2, 3]
        assert paired[0]["用户意见"].startswith("改成图标") and "QWidget#note[2]" in paired[0]["元素定位"]
        assert paired[1]["用户意见"] == "移到右边" and "QWidget#note[4]" in paired[1]["元素定位"]
        assert "QLineEdit#search" in paired[2]["元素定位"]
    assert not bar.notes and bar.overlay is None
    interrupted("服务中断")
    assert len(bar.notes) == 3 and not bar.input.text() and bar.send.isEnabled()
    bar.pin.click()
    qtbot.mouseClick(bar.overlay, LEFT, pos=bar.overlay.badges()[0])
    assert bar.overlay.editor.input.text().startswith("改成图标")


def test_review_reload_cancel_and_delete_annotations(studio, qtbot):
    panel = _notes(studio.page, qtbot)
    bar, card = panel.feedback, panel.widget
    bar.pin.click()
    marker = bar.overlay
    qtbot.mousePress(marker, LEFT, pos=QPoint(24, 30))
    qtbot.mouseRelease(marker, LEFT, pos=QPoint(108, 105))
    marker.editor.input.setText("缩小留白")
    marker.editor.save.click()
    qtbot.mouseClick(marker, LEFT, pos=card.buttons[2].mapTo(card, card.buttons[2].rect().center()))
    marker.editor.input.setText("文字对齐")
    bar.input.setText("统一颜色")
    install_point = panel.install.mapTo(panel, panel.install.rect().center())
    qtbot.mouseClick(panel.install, LEFT)
    assert bar.overlay is None and panel.reviewing
    qtbot.waitUntil(panel.edit.isVisible)
    assert panel.childAt(install_point) is panel.install
    assert panel.edit.mapTo(panel, QPoint()).y() < panel.top.height()
    assert panel.notice.y() < panel.content.y() and panel.notice.isVisible()
    assert not panel.track.session.installed
    assert panel.track.placement in panel.notice.text()
    assert panel.track.session.plugin in panel.notice.toolTip()
    panel.edit.click()
    assert not panel.reviewing and not panel.notice.toolTip()
    assert panel.childAt(install_point) is panel.install
    panel.reload.click()
    qtbot.waitUntil(lambda: panel.widget is not card and bar.isVisible())
    assert len(bar.notes) == 2 and "框选区域" in bar.annotation and bar.input.text() == "统一颜色"
    bar.pin.click()
    marker = bar.overlay
    qtbot.waitUntil(lambda: marker.bounds(bar.notes[1].target).isValid())
    qtbot.mouseClick(marker, LEFT, pos=marker.badges()[0])
    marker.editor.delete.click()
    assert len(marker.badges()) == 1
    qtbot.mouseClick(marker, LEFT, pos=marker.badges()[0])
    marker.editor.input.setText("放弃本次编辑")
    qtbot.keyClick(marker.editor.input, Qt.Key.Key_Escape)
    assert marker.editor.isHidden() and bar.notes[0].text == "文字对齐"
    qtbot.keyClick(marker, Qt.Key.Key_Escape)
    assert bar.overlay is None and len(bar.notes) == 1
    panel.widget.buttons[2].click()
    assert panel.widget.clicked == 1


@pytest.mark.parametrize("installed", [False, True])
def test_select_real_web_control_and_input(studio, qtbot, tmp_path, installed):
    page = studio.page
    scripts = Path(__file__).resolve().parents[2] / "plugins/system-skills/skills/ui-plugin-creator/scripts"
    if installed:
        root = tmp_path / "source/test-card"
    else:
        assert page.rpc_create("网页控件")["ok"]
        root = page._track.session.work / "pick-web"
    subprocess.run(
        [sys.executable, str(scripts / "scaffold_ui.py"), str(root), "--title", "网页", "--ui", "web", "--position", "right"],
        check=True, timeout=30,
    )
    if installed:
        shutil.copytree(root, tmp_path / "plugins/test-card", dirs_exist_ok=True)
        studio.reg.register_floating_card("test-card", "test-card", QWidget, container="right", title="网页")
        studio.reg.register_sidebar_item("test-card", "shortcut", "网页", group="custom", card_id="test-card")
        result = page.rpc_annotate("test-card", "shortcut", "sidebar")
        assert result["ok"], result
    else:
        subprocess.run([sys.executable, str(scripts / "preview_ui.py"), str(root), "--stage"], check=True, timeout=30)
    panel = page.trial
    bar = panel.feedback
    qtbot.waitUntil(bar.isVisible, timeout=10000)
    widget = panel.widget
    web = widget.view

    def js(source):
        results = []
        web.page().runJavaScript(source, results.append)
        qtbot.waitUntil(lambda: bool(results))
        return results[0]

    js("""(()=>{const root=document.querySelector('#root');
    root.innerHTML='<div id="actions"><button>复制</button><button><span>复制</span></button></div><input id="pass" type="password">';
    root.querySelector('input').value='secret123';
    window.clicked=0;
    root.addEventListener('click',()=>++window.clicked);
    })()""")

    def pos(selector):
        x, y = js(
            "(()=>{const r=document.querySelector('"
            + selector
            + "').getBoundingClientRect();return [(r.x+r.width/2)/innerWidth,(r.y+r.height/2)/innerHeight]})()"
        )
        return web.mapTo(widget, QPoint(round(web.width() * x), round(web.height() * y)))

    if not installed:
        bar.pin.click()
    marker = bar.overlay
    assert marker and marker.isVisible()
    point = pos("#actions span")
    _move(marker, point)
    qtbot.waitUntil(lambda: marker.hover is not None)
    assert marker.hover.selector == "div#actions > button:nth-of-type(2)"
    assert marker.hover.rect.contains(point)
    qtbot.mouseClick(marker, LEFT, pos=point)
    qtbot.waitUntil(marker.editor.isVisible)
    marker.editor.input.setText("改图标")
    qtbot.keyClick(marker.editor.input, Qt.Key.Key_Return)
    qtbot.mouseClick(marker, LEFT, pos=pos("#pass"))
    qtbot.waitUntil(marker.editor.isVisible)
    marker.editor.input.setText("加显示开关")
    assert "input#pass" in bar.annotation and "secret123" not in bar.annotation
    assert "改图标" in bar.annotation and "加显示开关" in bar.annotation
    assert js("window.clicked") == 0


def test_mixed_webviews_pick_and_reposition_in_the_right_document(studio, qtbot):
    panel = _notes(studio.page, qtbot)
    card, bar = panel.widget, panel.feedback
    # 像音乐播放器一样延迟挂载网页，不约定根控件上的属性名。不同文档使用相同的按钮 ID。
    panes = []
    for i, title in enumerate(("播放/暂停", "切换音源")):
        pane = QWidget(card)
        pane.setGeometry(10, 25 + i * 150, 236, 125)
        view = WebView(pane)
        view.setGeometry(10, 5, 216, 115)
        pane.show()
        with qtbot.waitSignal(view.loadFinished, timeout=8000):
            view.setHtml(f"""<!doctype html><meta charset="utf-8">
              <button id="action" title="{title}" style="position:absolute;inset:10px auto auto 15px;
                width:80px;height:40px"><svg width="20" height="20"><circle cx="10" cy="10" r="8"/></svg></button>
              <input id="pass" type="password" value="secret123" style="position:absolute;left:15px;top:66px">
            """)
        panes.append(pane)

    native = QPushButton("本地操作", card)
    native.setGeometry(138, 40, 100, 34)
    native.show()
    bar.pin.click()
    marker = bar.overlay

    def add(point, text):
        qtbot.mouseClick(marker, LEFT, pos=point)
        qtbot.waitUntil(marker.editor.isVisible)
        target = bar.notes[-1].target
        assert target.rect.contains(point)
        marker.editor.input.setText(text)
        marker.editor.save.click()
        return target

    first, second = panes
    _move(marker, first.pos() + QPoint(65, 35))
    qtbot.waitUntil(lambda: marker.hover is not None)
    assert marker.hover.selector == "button#action"
    play = add(first.pos() + QPoint(65, 35), "大一点")
    source = add(second.pos() + QPoint(65, 35), "放到右边")
    assert play.selector == source.selector == "button#action" and play.path != source.path
    assert "播放/暂停" in play.name and "切换音源" in source.name
    local = add(native.geometry().center(), "改成图标")
    assert not local.selector and "本地操作" in local.name
    password = add(second.pos() + QPoint(65, 80), "加显示开关")
    assert password.selector == "input#pass" and "secret123" not in bar.annotation
    assert bar.annotation.count("网页元素 button#action") == 2

    first.move(first.pos() + QPoint(0, 30))
    qtbot.waitUntil(lambda: marker.bounds(play) == play.rect.translated(0, 30))
    assert marker.bounds(source) == source.rect
    second.setFixedWidth(60)
    qtbot.waitUntil(lambda: marker.bounds(source).right() == second.geometry().right())
    second.hide()
    qtbot.waitUntil(lambda: marker.bounds(source).isEmpty())
    assert marker.bounds(play) == play.rect.translated(0, 30)
    second.show()
    qtbot.waitUntil(lambda: marker.bounds(source).isValid())
    bar.pin.click()
    bar.pin.click()
    qtbot.waitUntil(lambda: bar.overlay.bounds(play) == play.rect.translated(0, 30))
    qtbot.waitUntil(lambda: bar.overlay.bounds(source).right() == second.geometry().right())
    view = first.findChild(WebView)
    assert view is not None
    with qtbot.waitSignal(view.loadFinished, timeout=8000):
        view.setHtml('<button id="action" style="position:absolute;left:46px;top:10px">新版</button>')
    qtbot.waitUntil(lambda: bar.overlay.bounds(play).left() == play.rect.left() + 31)
    second.setParent(None)
    second.deleteLater()
    bar.overlay.reposition()
    assert bar.overlay.bounds(source).isEmpty()
    assert bar.overlay.bounds(play).left() == play.rect.left() + 31


def test_qt_item_view_scroll_resize_and_resume(studio, qtbot):
    panel = _notes(studio.page, qtbot)
    card, bar = panel.widget, panel.feedback
    table = QListWidget(card)
    table.addItems(["不要发到对话"] * 60)
    table.setGeometry(10, 30, 220, 210)
    table.show()
    table.raise_()
    bar.pin.click()
    marker = bar.overlay

    def point():
        viewport = table.viewport()
        assert viewport is not None
        return viewport.mapTo(card, table.visualItemRect(table.item(5)).center())

    original = point()
    qtbot.mouseClick(marker, LEFT, pos=original)
    marker.editor.input.setText("第六条加底色")
    marker.editor.save.click()
    assert "第 6 行" in bar.annotation and "不要发到对话" not in bar.annotation
    assert table.currentRow() == -1
    QApplication.sendEvent(
        marker,
        QWheelEvent(
            QPointF(original),
            QPointF(marker.mapToGlobal(original)),
            QPoint(),
            QPoint(0, -120),
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
            Qt.ScrollPhase.ScrollUpdate,
            False,
        ),
    )
    qtbot.waitUntil(lambda: point().y() < original.y(), timeout=1000)
    target = bar.notes[0].target
    assert marker.bounds(target).contains(point())
    bar.pin.click()
    scroll = table.verticalScrollBar()
    assert scroll is not None
    scroll.setValue(0)
    table.resize(166, 230)
    bar.pin.click()
    assert bar.overlay.bounds(target).center() == point()
    marker = bar.overlay
    qtbot.mouseClick(marker, LEFT, pos=marker.badges()[0])
    marker.editor.input.setText("给选中行加颜色")
    panel.back.click()
    assert bar.overlay is None and bar.notes[0].text == "给选中行加颜色"
