import pytest
from PyQt5.QtCore import QEvent, QPoint, QPointF, Qt
from PyQt5.QtGui import QMouseEvent, QWheelEvent
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QScrollArea, QTabWidget, QWidget

from plugins.foundation.utils import app_state
from plugins.qt_frontend.widgets.question_edge_navigator import QuestionEdgeNavigator, QuestionPreview, question_previews


def test_navigation_keeps_chat_geometry_and_browses_all_rows(qapp):
    area = QScrollArea()
    body = QWidget()
    body.resize(580, 2000)
    area.setWidget(body)
    area.resize(640, 480)
    area.show()
    qapp.processEvents()
    viewport = area.viewport()
    bounds = viewport.geometry(), body.geometry()
    edge = QuestionEdgeNavigator(viewport)
    selected = []
    edge.questionClicked.connect(selected.append)
    edge.set_questions([QuestionPreview(str(i), str(i)) for i in range(10000)], "a")
    rail = edge.surface.geometry()
    origin = viewport.mapToGlobal(QPoint())
    assert 0 <= rail.left() - origin.x() < 24
    assert abs(rail.center().y() - origin.y() - viewport.height() // 2) <= 1
    QTest.keyClick(edge, Qt.Key_Return)
    QTest.qWait(400)
    assert edge.preview.isVisible() and edge.preview.geometry().left() > rail.right()
    assert edge.surface.geometry().left() == rail.left()
    assert (viewport.geometry(), body.geometry()) == bounds
    QTest.keyClick(edge, Qt.Key_End)
    QTest.keyClick(edge, Qt.Key_Return)
    assert selected == [9999]
    QTest.qWait(400)
    assert not edge.preview.isVisible()
    assert not edge.enter_timer.isActive() and not edge.leave_timer.isActive()
    area.close()
    assert not edge.surface.isVisible()


def test_native_rail_yields_to_overlapping_notification(qapp, qtbot):
    from plugins.qt_frontend.qt import InfoBar, InfoBarPosition

    viewport = QWidget()
    qtbot.addWidget(viewport)
    viewport.resize(640, 480)
    viewport.show()
    edge = QuestionEdgeNavigator(viewport)
    edge.set_questions([QuestionPreview("问题", "q")], "notice")
    edge.expand(keyboard=True)
    edge.anim.setCurrentTime(edge.anim.duration())
    notice = InfoBar.info("提示", "操作结果", duration=-1, position=InfoBarPosition.NONE, parent=viewport)
    notice.move(viewport.mapFromGlobal(edge.preview.geometry().topLeft()))
    qtbot.waitUntil(lambda: edge.preview.isHidden() and edge.surface.isVisible())
    notice.move(viewport.mapFromGlobal(edge.surface.geometry().topLeft()))
    qtbot.waitUntil(edge.surface.isHidden)
    notice.close()
    # InfoBar 的 closeEvent 调用 deleteLater，测试中显式派发本轮延迟删除。
    qapp.sendPostedEvents(notice, QEvent.DeferredDelete)
    qtbot.waitUntil(edge.surface.isVisible)
    edge.expand(keyboard=True)
    edge.anim.setCurrentTime(edge.anim.duration())
    qtbot.waitUntil(edge.preview.isVisible)


@pytest.mark.parametrize("layer", ["surface", "preview"])
def test_history_mouse_jump_keeps_preview_open(qapp, qtbot, layer):
    viewport = QWidget()
    qtbot.addWidget(viewport)
    viewport.resize(640, 480)
    viewport.show()
    edge = QuestionEdgeNavigator(viewport)
    edge.set_questions([QuestionPreview("历史问题", "q")], "s")
    cursor = edge.surface.mapToGlobal(edge.surface.rect().center())
    edge._cursor_position = lambda: cursor
    edge.expand()
    edge.anim.setCurrentTime(edge.anim.duration())
    assert edge.opened and edge.preview.isVisible()

    target = getattr(edge, layer)
    pos = QPoint(30, 27) if layer == "preview" else target.rect().center()
    cursor = target.mapToGlobal(pos)
    with qtbot.waitSignal(edge.questionClicked) as signal:
        QTest.mouseClick(target, Qt.LeftButton, pos=pos)
    assert signal.args == [0]
    edge._check_pointer()
    assert edge.opened and edge.preview.isVisible()

    cursor = viewport.mapToGlobal(viewport.rect().bottomRight())
    qtbot.waitUntil(lambda: not edge.opened and not edge.preview.isVisible())


def test_session_switch_cancels_slide_and_empty_hides_rail(qapp):
    viewport = QWidget()
    viewport.resize(640, 480)
    viewport.show()
    edge = QuestionEdgeNavigator(viewport)
    edge.set_questions([QuestionPreview("旧会话", "old")], "a")
    QTest.keyClick(edge, Qt.Key_Return)
    edge.anim.setCurrentTime(60)
    assert 0 < edge.progress < 1
    edge.set_questions([QuestionPreview("新会话", "new")], "b")
    assert not edge.opened and not edge.preview.isVisible()
    edge.expand(keyboard=True)
    QTest.keyClick(edge, Qt.Key_Escape)
    QTest.qWait(200)
    assert not edge.opened
    edge.set_questions([], "c")
    assert not edge.surface.isVisible() and not edge.preview.isVisible()
    viewport.close()


def test_cocoa_tab_switch_keeps_native_preview_hidden(qapp, qtbot):
    if qapp.platformName() != "cocoa":
        pytest.skip("检查 macOS 原生预览窗口")
    from qframelesswindow.utils.mac_utils import getNSWindow

    tabs = QTabWidget()
    qtbot.addWidget(tabs)
    viewport = QWidget()
    tabs.addTab(viewport, "会话")
    tabs.addTab(QWidget(), "其他")
    tabs.resize(640, 480)
    tabs.show()
    edge = QuestionEdgeNavigator(viewport)
    edge._cursor_position = lambda: tabs.tabBar().mapToGlobal(tabs.tabBar().rect().center())
    edge.set_questions([QuestionPreview("历史问题", "q")], "s")
    owner = getNSWindow(tabs.winId())
    rail = getNSWindow(edge.surface.winId())
    preview = getNSWindow(edge.preview.winId())

    for _ in range(2):
        QTest.keyClick(edge, Qt.Key_Return)
        qtbot.waitUntil(lambda: edge.preview.isVisible() and preview.isVisible())
        assert preview.parentWindow() == owner
        tabs.setCurrentIndex(1)
        assert not rail.isVisible() and not preview.isVisible()
        tabs.setCurrentIndex(0)
        assert rail.isVisible() and rail.parentWindow() == owner
        assert not edge.opened and not edge.preview.isVisible()
        # Qt 已经收起了卡片，仍需检查 AppKit 有没有把隐藏窗口带到前台。
        assert not preview.isVisible()


def test_hover_tracks_row_keeps_reading_and_persists_bookmark(qapp, monkeypatch):
    store = {}
    monkeypatch.setattr(app_state, "get", store.get)
    monkeypatch.setattr(app_state, "set", store.__setitem__)
    viewport = QWidget()
    viewport.resize(620, 480)
    viewport.show()
    edge = QuestionEdgeNavigator(viewport)
    rows = [QuestionPreview(f"问题 {i}", str(i), [f"这是第 {i} 条回复。" * 30]) for i in range(70)]
    selected = []
    edge.questionClicked.connect(selected.append)
    edge.set_questions(rows, "s")
    # 合成鼠标事件不会移动真实光标，指针轮询只对真实悬停生效。
    edge.pointer_timer.timeout.disconnect(edge._check_pointer)
    edge.set_reading(48)
    start, end = edge.slot_bounds(edge.slot_for_row(48))
    assert start <= 48 < end
    rail = edge.surface
    image = rail.grab().toImage()
    assert max(image.pixelColor(x, y).alpha() for x in range(image.width()) for y in range(image.height())) > 100
    pos = QPoint(8, 24)
    idx = rail.row_at(pos)
    # 移动事件按真实光标复核；把合成事件的位置投影成当前光标。
    edge._cursor_position = lambda: rail.mapToGlobal(pos)
    qapp.sendEvent(rail, QMouseEvent(QEvent.MouseMove, QPointF(pos), Qt.NoButton, Qt.NoButton, Qt.NoModifier))
    QTest.qWait(275)
    assert edge.current == idx and edge.preview.title == rows[idx].title
    assert edge.preview.body.endswith("…")
    edge.set_reading(49)
    assert (edge.current, edge.reading) == (idx, 49)
    qapp.sendEvent(rail, QEvent(QEvent.Leave))
    qapp.sendEvent(edge.preview, QEvent(QEvent.Enter))
    QTest.qWait(200)
    assert edge.opened
    QTest.mouseClick(edge.preview.bookmark, Qt.LeftButton)
    assert edge.preview.bookmark.isChecked() and rows[idx].key in edge.bookmarks
    QTest.mouseClick(edge.preview, Qt.LeftButton, pos=QPoint(30, 27))
    assert selected == [idx]
    edge.set_questions(rows[:2], "other")
    assert not edge.bookmarks
    edge.set_questions(rows, "s")
    assert edge.bookmarks == {rows[idx].key}
    viewport.close()


def test_wheel_keeps_preview_under_pointer_when_viewport_is_narrow(qapp):
    viewport = QWidget()
    viewport.resize(210, 125)
    viewport.show()
    edge = QuestionEdgeNavigator(viewport)
    rows = [QuestionPreview(f"条目 {i}", str(i), ["长摘要" * 60]) for i in range(40)]
    edge.set_questions(rows, "wheel")
    rail = edge.surface
    pos = QPoint(9, 25)
    event = QWheelEvent(
        QPointF(pos),
        QPointF(rail.mapToGlobal(pos)),
        QPoint(),
        QPoint(0, -120),
        Qt.NoButton,
        Qt.NoModifier,
        Qt.NoScrollPhase,
        False,
    )
    before = rail.row_at(pos)
    edge._cursor_position = lambda: rail.mapToGlobal(pos)
    qapp.sendEvent(rail, event)
    assert edge.current == before + 1 == rail.row_at(pos)
    edge.expand()
    edge.anim.setCurrentTime(edge.anim.duration())
    origin = viewport.mapToGlobal(QPoint())
    assert viewport.rect().contains(edge.preview.geometry().translated(-origin))
    selected = []
    edge.questionClicked.connect(selected.append)
    expected = edge.current
    QTest.mouseClick(rail, Qt.LeftButton, pos=pos)
    assert selected == [expected]
    viewport.close()


def test_preview_pairs_consecutive_questions_and_skips_internal_content():
    rows = question_previews(
        [
            {"role": "user", "content": "相同的问题"},
            {"role": "user", "content": "相同的问题"},
            {"role": "assistant", "content": "正在查询"},
            {"role": "user", "content": "内部事件", "_hook_event": "SessionStart"},
            {"role": "tool", "content": "内部工具结果"},
            {"role": "assistant", "content": [{"type": "text", "text": "<think>过程</think>**答复**"}]},
            {"role": "assistant", "content": [{"type": "reasoning", "content": "内部推理"}]},
        ]
    )
    assert [r.excerpt for r in rows] == ["", "答复"]
    assert rows[0].key != rows[1].key


def test_history_question_titles_keep_text_boundaries_and_persisted_keys():
    from hashlib import blake2s

    question = "  第一行\n第二行\t" + "问" * 180
    rows = question_previews(
        [
            {"role": "user", "content": question, "ts_ms": 47},
            {"role": "user", "content": [{"type": "text", "text": question}], "ts_ms": 47},
            {"role": "user", "content": ""},
            {"role": "user", "content": "问" * 180},
        ]
    )
    # 复合内容的文本提取会 strip，两个输出分别按各自的完整原文生成持久化书签。
    for row, text in zip(rows[:2], (question, question.strip()), strict=True):
        assert row.title == " ".join(text[:180].split()) + "…"
        assert row.key == f"47/{blake2s(text.encode(), digest_size=12).hexdigest()}/1"
    assert rows[2].title == "附件" and rows[3].title == "问" * 180
    assert QuestionPreview(title=" 已排版\n标题 ", key="custom").title == " 已排版\n标题 "


def test_scroll_does_not_reassign_long_history_ticks(qapp):
    panel = QWidget()
    panel.setObjectName("chatWrapper")
    panel.resize(1100, 550)
    area = QScrollArea(panel)
    area.setGeometry(200, 30, 700, 410)
    panel.show()
    edge = QuestionEdgeNavigator(area.viewport(), area)
    edge.set_questions([QuestionPreview(str(i), str(i)) for i in range(10000)], "long")
    rail = edge.surface
    first = QPoint(2, 5)
    last = QPoint(2, rail.height() - 6)
    points = [first, rail.rect().center(), last]
    mapping = [rail.row_at(p) for p in points]
    assert mapping[0] == 0 and mapping[-1] == 9999
    rect = rail.geometry()
    assert rect.left() == panel.mapToGlobal(QPoint()).x()
    for row in (4500, 5001, 5300, 9999, 1):
        edge.set_reading(row)
        assert mapping == [rail.row_at(p) for p in points]
        assert rail.geometry() == rect
    area.setGeometry(0, 30, 1100, 410)
    qapp.processEvents()
    narrow_bounds = area.viewport().geometry()
    assert rail.width() == 12
    edge.expand(keyboard=True)
    edge.anim.setCurrentTime(edge.anim.duration())
    assert edge.preview.isVisible() and area.viewport().geometry() == narrow_bounds
    edge.set_questions([], "empty")
    assert area.viewport().geometry() == narrow_bounds
    panel.close()


def test_popup_region_unites_inline_dialog_and_owned_popup(qapp):
    from PyQt5.QtWidgets import QDialog

    viewport = QWidget()
    viewport.resize(500, 300)
    edge = QuestionEdgeNavigator(viewport)
    embedded = QDialog(viewport, Qt.Widget)
    embedded.setGeometry(15, 15, 50, 50)
    popup = QDialog(viewport)
    popup.resize(60, 60)
    viewport.show()
    try:
        embedded.show()
        popup.move(viewport.mapToGlobal(QPoint(180, 120)))
        popup.show()
        qapp.processEvents()
        region = edge._visible_popup_region()
        assert region.contains(embedded.mapToGlobal(embedded.rect().center()))
        assert region.contains(popup.frameGeometry().center())
        edge._recheck_occlusion()
    finally:
        popup.close()
        viewport.close()

def test_stationary_cursor_never_expands_until_real_move(qapp):
    viewport = QWidget()
    viewport.resize(640, 480)
    viewport.show()
    edge = QuestionEdgeNavigator(viewport)
    edge.set_questions([QuestionPreview("问题", "q")], "s")
    rail = edge.surface
    pos = QPoint(8, 10)
    edge._cursor_position = lambda: rail.mapToGlobal(pos)
    # 切标签页/浮层重新显示时 AppKit 补发进入事件：光标没动，不得展开。
    qapp.sendEvent(rail, QEvent(QEvent.Enter))
    assert not edge.enter_timer.isActive()
    # 光标没移动的补发移动事件同样不算悬停。
    edge._last_cursor = rail.mapToGlobal(pos)
    qapp.sendEvent(rail, QMouseEvent(QEvent.MouseMove, QPointF(pos), Qt.NoButton, Qt.NoButton, Qt.NoModifier))
    assert not edge.enter_timer.isActive()
    # 真实移动（光标位移）才允许展开。
    edge._last_cursor = rail.mapToGlobal(pos) - QPoint(40, 0)
    qapp.sendEvent(rail, QMouseEvent(QEvent.MouseMove, QPointF(pos), Qt.NoButton, Qt.NoButton, Qt.NoModifier))
    assert edge.enter_timer.isActive()
    edge.enter_timer.stop()
    viewport.close()

def test_pointer_poll_collapses_after_cursor_leaves(qapp):
    viewport = QWidget()
    viewport.setGeometry(300, 300, 640, 480)
    viewport.show()
    qapp.processEvents()
    edge = QuestionEdgeNavigator(viewport)
    edge.set_questions([QuestionPreview("问题", "q")], "s")
    cursor = edge.surface.mapToGlobal(edge.surface.rect().center())
    edge._cursor_position = lambda: cursor
    edge.expand()
    edge.anim.setCurrentTime(edge.anim.duration())
    assert edge.opened and edge.preview.isVisible()
    # macOS 子窗口间可能收不到 leave：光标离开发条和卡片后，轮询必须收起。
    cursor = viewport.mapToGlobal(QPoint(9, 9))
    edge._check_pointer()
    assert not edge.opened
    viewport.close()
