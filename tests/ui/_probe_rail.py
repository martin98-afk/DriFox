import pytest
from PyQt5.QtCore import Qt, QRect, QPoint
from PyQt5.QtWidgets import QWidget,QAbstractButton
@pytest.mark.ui
def test_ux(ui_app, qtbot):
    from plugins.qt_frontend.dependencies import conversation_activity as a
    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry
    tm, chat = ui_app["tm"], ui_app["chat_window"]
    qtbot.waitUntil(lambda: not chat._initialization_in_progress, timeout=30000)
    panel, bar, strip = tm._tab_panel, tm.titleBar, tm._activity_strip
    def click(btn):
        assert btn.isVisible() and btn.isEnabled()
        qtbot.mouseClick(btn, Qt.LeftButton)
        qtbot.wait(470)
    def snap(tag, width=395):
        qtbot.wait(220)
        tm.grab(QRect(0,0,width,tm.height())).save("/Users/dingma/.codex/visualizations/2027/01/01/01a2cfb1-788b-77c1-a0ba-0bba93f26416/before-"+tag+".png")
        print(tag,panel._collapsed,tm._splitter.sizes(),panel._active_index,[(type(i).__name__,getattr(i,'_selected','')) for i in panel._items])
        for b in [bar._sidebar_btn,bar._workbench_btn]+panel.findChildren(QAbstractButton):
            if b.isVisible():
                pos=b.mapTo(tm,QPoint())
                print(b.toolTip(),b.text(),pos.x(),pos.y(),b.width(),b.height(),b.isEnabled())
    tm.resize(1350,820)
    tm.set_workbench_visible(False, animate=False)
    qtbot.wait(600)
    if panel._collapsed: click(bar._sidebar_btn)
    snap("initial")
    for j,(title,state,project) in enumerate([("优化界面","RUNNING","DriFox"),("修复测试","WAITING_ANSWER","DriFox"),("校对文档","ERROR","Docs"),("构建配置","RUNNING","DriFox"),("更新说明","RUNNING","")]):
        strip.apply(str(j),a.ActivityRow(str(j),getattr(a.ActivityState,state),title,project))
    strip.apply("3",None)
    strip.set_active_session("1")
    snap("expanded")
    click(bar._sidebar_btn)
    snap("compact",220)
    click(bar._workbench_btn)
    snap("both",tm.width())
    click(bar._workbench_btn)
    reg=UIPluginRegistry.get_instance()
    reg.register_floating_card('test-snap','test-snap',QWidget,"left",title="项目文件")
    panel._on_ui_plugin_clicked('test-snap')
    qtbot.wait(500)
    snap('plugin')
    tm.resize(780,520)
    snap("short")
    reg.hide_floating_card_globally('test-snap')
    reg.unload_plugin('test-snap')
    for sid in strip.session_ids(): strip.discard(sid)
