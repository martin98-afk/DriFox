import json
from types import SimpleNamespace

import pytest
from PyQt5.QtCore import QPoint, Qt
from PyQt5.QtWidgets import QTextEdit

from app.widgets import scatter_plot
from app.widgets.card_render_core import _render_render_fence
from app.widgets.servo_view import servo_host_path


def test_scatter_payload_is_inert_and_invalid_coordinates_report_failure():
    assert "</script><img" not in scatter_plot.scatter_document('{"points":[[1,2,"</script><img>"]]}')
    assert "chart-failure" in _render_render_fence("scatter", '{"points":[["NaN",1]]}')
    assert "data-widget-src" not in _render_render_fence("scatter-streaming", '{"points":[')


@pytest.mark.skipif(servo_host_path() is None, reason="需要 Servo release 宿主")
@pytest.mark.parametrize("software", [False, True], ids=["webgl", "canvas2d"])
def test_scatter_selection_appends_to_existing_draft(qtbot, monkeypatch, software):
    from app.main_widget import OpenAIChatToolWindow
    from app.widgets.card_viewers import CodeWebViewer

    # 仅观测沙箱内部状态；实际选择及提交均用 Qt 输入事件。
    template = scatter_plot._template()
    if software:
        template = """<script>const getContext=HTMLCanvasElement.prototype.getContext;
        HTMLCanvasElement.prototype.getContext=function(type,...args){
          return type==='webgl'?null:getContext.call(this,type,...args);
        };</script>""" + template
    probe = """<script>setInterval(() => {
      function rect(id) { const r=document.getElementById(id).getBoundingClientRect();
        return [r.x,r.y,r.width,r.height]; }
      parent.postMessage({scatterProbe:{plot:rect('axes'), draft:rect('draft'),
          selected:document.getElementById('status').textContent}}, '*');
    }, 50);</script>"""
    monkeypatch.setattr(scatter_plot, "_template", lambda: template + probe)
    view = CodeWebViewer()
    qtbot.addWidget(view)
    view.resize(540, 480)
    view.show()
    qtbot.waitUntil(lambda: view._is_js_ready, timeout=15000)
    js = view._run_js_sync
    js("addEventListener('message', e => {if(e.data.scatterProbe) window.scatterProbe=e.data.scatterProbe})")
    editor = QTextEdit()
    qtbot.addWidget(editor)
    editor.setPlainText("已有草稿")
    owner = SimpleNamespace(input_area=editor)
    view.contextActionRequested.connect(lambda text, action: OpenAIChatToolWindow.handle_recommended_question(owner, text, action))
    spec = {"title":"样本","x":"时间","y":"温度","points":[[1,1,"A"],[2,2,"B"],[3,3,"C"]]}
    view.append_chunk("```scatter\n"+json.dumps(spec,ensure_ascii=False)+"\n```")
    view.finish_streaming()
    qtbot.waitUntil(lambda: bool(js("window.scatterProbe")), timeout=10000)
    qtbot.waitUntil(lambda: js("document.querySelector('iframe').offsetHeight") > 250)
    frame = js("(() => {const r=document.querySelector('iframe').getBoundingClientRect();return [r.x,r.y]})()")
    probe_state = js("window.scatterProbe")
    def pos(x, y):
        return QPoint(round(frame[0]+x),round(frame[1]+y))
    x,y,w,h = probe_state["plot"]
    qtbot.mousePress(view, Qt.LeftButton, pos=pos(x+52,y+20))
    qtbot.mouseMove(view, pos=pos(x+w-24,y+h-35))
    qtbot.mouseRelease(view, Qt.LeftButton, pos=pos(x+w-24,y+h-35))
    qtbot.waitUntil(lambda: "已选 3" in js("window.scatterProbe.selected"), timeout=5000)
    x,y,w,h = js("window.scatterProbe.draft")
    qtbot.mouseClick(view, Qt.LeftButton, pos=pos(x+w/2,y+h/2))
    qtbot.waitUntil(lambda: "C（时间=3，温度=3）" in editor.toPlainText())
    assert editor.toPlainText().startswith("已有草稿\n\n请分析「样本」中选中的 3 个点")
    # 在图面键盘定位并选择单点。
    x,y,w,h = js("window.scatterProbe.plot")
    qtbot.mouseClick(view, Qt.LeftButton, pos=pos(x+2, y+2))
    qtbot.keyClick(view, Qt.Key_Right)
    qtbot.keyClick(view, Qt.Key_Space)
    qtbot.waitUntil(lambda: "已选 1 个点 · A" in js("window.scatterProbe.selected"))

