"""真实 Servo 会话列表与 Qt 预览卡的离屏联动。"""

from importlib import import_module

import pytest
from PyQt5.QtCore import QPoint

from plugins.qt_frontend.capabilities.ui_core import _ui_session_preview
from plugins.qt_frontend.widgets import tab_hover_card
from plugins.qt_frontend.widgets.servo_view import servo_host_path
from tests.plugins.test_history_splitter import _move_pointer
from tests.plugins.test_history_web_switcher import _reader

pytestmark = pytest.mark.skipif(servo_host_path() is None, reason="需要本地 Servo 宿主")


def test_session_preview_follows_web_row(qtbot, monkeypatch, qapp, tmp_path):
    web = import_module("plugins.history-manager.ui.history_web_page")
    repo = tmp_path / "DriFox"
    (repo / ".git" / "refs").mkdir(parents=True)
    (repo / ".git" / "objects").mkdir()
    (repo / ".git" / "HEAD").write_bytes(b"ref: refs/heads/dev\n")
    titles = ["整理本周变更", "检查会话切换时的滚动位置和消息渲染", "校对设置面板", "优化搜索体验", "本地构建"]
    records = [
        {"session_id": f"s{i}", "project": "DriFox", "title": titles[i] if i < len(titles) else f"会话 {i}"}
        for i in range(160)
    ]
    records[1]["worktree_path"] = str(repo)
    records[1]["preview"] = "检查会话切换时的滚动位置和消息渲染，避免列表滚动后位置错乱"
    records[1]["last_user_ts"] = "2026-12-20 03:00:00"
    records[1]["last_time"] = "2026-12-01 01:00:00"
    web._RELATIVE_TIME_CACHE.clear()
    monkeypatch.setattr(
        web,
        "format_relative_time",
        lambda value: "3 周前" if value == "2026-12-20 03:00:00" else f"时间:{value}",
    )
    roots = []
    apis = {
        "session.history": {"list": lambda *a: records},
        "project.read": {"root_dirs": lambda names: roots.append(names) or {}},
        "ui.session_preview": _ui_session_preview(None),
    }
    monkeypatch.setattr(web, "_api", apis.get)
    monkeypatch.setattr(web.HistoryPage, "_snapshot", staticmethod(lambda: {"session_id": "s0"}))
    monkeypatch.setattr(web.HistoryPage, "_runtime_states", staticmethod(lambda: {"s1": "streaming"}))
    monkeypatch.setattr(web.HistoryPage, "_load_preferences", staticmethod(lambda: {"layout": "merged"}))
    page = web.HistoryPage(context={"embedded": True})
    qtbot.addWidget(page)
    page.setGeometry(10, 40, 320, 480)
    page.show()
    js = _reader(page, qtbot)
    qtbot.waitUntil(lambda: page._ready and js("!!host.querySelector('.history.current')"), timeout=10000)
    view = page._servo_view
    qtbot.waitUntil(lambda: not view._image.isNull())
    points = js("""Array.from(host.querySelectorAll('.history')).slice(0,5).map(node=>{
        const r=node.getBoundingClientRect();return Math.round(r.top+r.height/2);
    })""")

    # 仅模拟本卡守卫读取的坐标，不移动桌面指针。
    class Cursor:
        y = int(points[1])

        @staticmethod
        def pos():
            return view.mapToGlobal(QPoint(25, Cursor.y))

    monkeypatch.setattr(tab_hover_card, "QCursor", Cursor)
    _move_pointer(qapp, view, points[0])
    qtbot.waitUntil(lambda: js("previewRow?._item.id") == "s0")
    _move_pointer(qapp, view, points[1])
    qtbot.waitUntil(lambda: js("previewRow?._item.id") == "s1")
    assert page._session_preview is None
    qtbot.waitUntil(lambda: page._session_preview is not None and page._session_preview.isVisible(), timeout=3000)
    card = page._session_preview
    assert card._payload["title"] == titles[1] and card._payload["state"] == "streaming"
    assert card._payload["desc"] == records[1]["preview"]
    assert card._payload["time"] == "3 周前"
    assert card._desc_lines and card._time_text == "3 周前"
    assert card._payload["branch"] == "dev" and card._payload["worktree"] == "主工作树"
    assert not roots
    assert abs(card.frameGeometry().center().y() - Cursor.pos().y()) <= 2
    assert card.x() + tab_hover_card._SHADOW == view.mapToGlobal(QPoint(view.width(), 0)).x() + tab_hover_card._GAP
    assert js("host.querySelector('.current')._item.id") == "s0"
    page.emit("state", {"rows": {"s1": "question"}})
    qtbot.waitUntil(lambda: card._payload["state"] == "question")
    page.run_js("host.scrollTop=100*rowHeight()")
    qtbot.waitUntil(lambda: not card.isVisible())
    qtbot.waitUntil(lambda: js("!previewRow && !host.classList.contains('run-state-scrolling')"))
    expected = js(f"document.elementFromPoint(25,{points[3]}).closest('.list-item')._item.title")
    assert expected not in titles
    Cursor.y = int(points[3])
    _move_pointer(qapp, view, points[3])
    qtbot.waitUntil(lambda: card.isVisible(), timeout=3000)
    assert card is page._session_preview and card._payload["title"] == expected
    assert roots == [["DriFox"]]
    _move_pointer(qapp, view, points[2])
    qtbot.waitUntil(lambda: not card.isVisible())
    Cursor.y = int(points[1])
    _move_pointer(qapp, view, points[1])
    qtbot.waitUntil(lambda: card.isVisible(), timeout=3000)
    page.hide()
    assert not card.isVisible() and not card._guard.isActive()
    web._RELATIVE_TIME_CACHE.clear()
