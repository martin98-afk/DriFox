"""文件名即时查询和设置面板长列表的操作回归。"""

from importlib import import_module

from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import QScrollArea

from plugins.qt_frontend.widgets.model_list_edit_dialog import ModelListEditorWidget, _ModelRowWidget


def test_tree_local_filter_uses_original_paths(qtbot, monkeypatch, tmp_path):
    cards = import_module("plugins.file-tree.ui.cards")
    card = cards.FileTreeCard()
    qtbot.addWidget(card)
    names = ["Example.txt", "Example.md", "notes.md"]
    model, proxy = card._source_model, card._proxy_model
    model.set_project(str(tmp_path), [cards._DirEntry(n, str(tmp_path / n), False) for n in names])
    calls = []
    original = proxy._path_key
    monkeypatch.setattr(proxy, "_path_key", lambda path: calls.append(path) or original(path))
    card._search_edit.setText("EXAMPLE")
    assert proxy.rowCount() == 2
    card._search_edit.setText("example.m")
    assert proxy.rowCount() == 1 and proxy.index(0, 0).data() == "Example.md"
    assert not calls
    # 磁盘索引可能以等价路径返回，不能沿用本地快路径。
    proxy.set_match_results([str(tmp_path) + "/./notes.md"], [])
    assert proxy.rowCount() == 1 and proxy.index(0, 0).data() == "notes.md"
    card._close_search()
    assert proxy.rowCount() == 3


def test_model_jump_reuses_rows_and_rebinds_controls(qtbot, monkeypatch):
    scroll = QScrollArea()
    qtbot.addWidget(scroll)
    scroll.setWidgetResizable(True)
    scroll.resize(920, 475)
    names = [f"model-{i:04}" for i in range(500)]
    created = []
    init = _ModelRowWidget.__init__

    def observe(row, *args, **kwargs):
        init(row, *args, **kwargs)
        created.append(row)

    monkeypatch.setattr(_ModelRowWidget, "__init__", observe)
    edited = []
    monkeypatch.setattr(ModelListEditorWidget, "_on_row_edit_caps", lambda self, name: edited.append(name))
    monkeypatch.setattr(
        ModelListEditorWidget,
        "_caps_for",
        lambda self, name: {"context_limit": 32000, "cost": {"input": 1.5}} if name == names[-1] else {},
    )
    editor = ModelListEditorWidget(names)
    editor.set_disabled_models([names[-1]])
    scroll.setWidget(editor)
    scroll.show()
    bar = scroll.verticalScrollBar()
    view = editor.listWidget

    def settled():
        rect = view.viewport().visibleRegion().boundingRect()
        if rect.isEmpty() or editor._row_build_timer.isActive():
            return False
        return all(
            view.itemWidget(item) is not None
            for y in range(rect.top(), rect.bottom() + 1, 16)
            if (item := view.itemAt(rect.center().x(), y)) is not None
        )

    qtbot.waitUntil(settled)
    for i in range(1, 12):
        bar.setValue(round(bar.maximum() * i / 11))
        qtbot.waitUntil(settled)
    assert len(created) <= 48
    last = editor._row_of(names[-1])
    assert last is not None and not last.switch.isChecked()
    assert last.sub_label.text() == "上下文 32K" and last.price_labels[0].text() == "$1.50"
    assert last.name_label._full_text == names[-1]
    last.caps_btn.click()
    assert edited == [names[-1]]
    last.switch.click()
    assert not editor.get_disabled_models()
    assert editor.get_models() == names
    for row in editor._mounted_widgets():
        if row is not last:
            assert not row.sub_label.text() and row.price_labels[0].text() == "-"
    assert view.item(view.count() - 1).data(Qt.UserRole) == names[-1]


def test_model_invert_one_signal_and_preserves_hidden(qtbot):
    editor = ModelListEditorWidget(["one", "other", "two", "three", "four"])
    qtbot.addWidget(editor)
    view = editor.listWidget
    view.item(0).setSelected(True)
    view.item(2).setSelected(True)
    editor.searchEdit.setText("t")
    changes = []
    view.itemSelectionChanged.connect(lambda: changes.append(editor._selected_names()))
    editor._invert_selection()
    assert changes == [["one", "other", "three"]]


def test_preview_reversal_and_window_resize(qtbot, monkeypatch):
    from PyQt5.QtWidgets import QWidget

    from plugins.qt_frontend.utils.design_tokens import Animations
    from plugins.qt_frontend.widgets.sidebar_hover_preview import HoverPreviewOverlay

    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    host = QWidget()
    host.resize(900, 600)
    qtbot.addWidget(host)
    overlay = HoverPreviewOverlay(host, "right", 38)
    content = QWidget()
    overlay.set_content(content, target_width=400)
    overlay.slide_in(400)
    anim = overlay._slide
    anim.setCurrentTime(95)
    mid = overlay.width()
    assert 0 < mid < 400
    cancelled = []
    overlay.slide_out(lambda: cancelled.append(True))
    anim.setCurrentTime(10)
    start = overlay.width()
    overlay.slide_in(400)
    assert overlay.width() == start
    assert anim.duration() < Animations.ENTER_MS
    anim.setCurrentTime(anim.duration())
    assert not cancelled and overlay.width() == 400
    host.resize(300, 500)
    overlay.sync_to_window()
    assert overlay.width() == content.width() == 300 - overlay.EDGE_INSET
    host.resize(900, 600)
    overlay.sync_to_window()
    assert overlay.width() == content.width() == 400
    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
    overlay.slide_out(lambda: cancelled.append(True))
    assert not anim.state() and cancelled == [True] and overlay._current_w == 0


def test_temporary_menus_are_released(qtbot, monkeypatch):
    from PyQt5.QtCore import QCoreApplication, QEvent, QPoint
    from PyQt5.QtGui import QContextMenuEvent
    from PyQt5.QtWidgets import QMenu

    from plugins.qt_frontend.widgets.bottom_input_area import SendableTextEdit
    from plugins.qt_frontend.widgets.card_viewers import PlainTextViewer

    editor = ModelListEditorWidget(["demo"])
    draft = SendableTextEdit()
    viewer = PlainTextViewer()
    for widget in (editor, draft, viewer):
        qtbot.addWidget(widget)
    monkeypatch.setattr(QMenu, "exec_", lambda *_: None)
    for _ in range(5):
        editor._on_context_menu(QPoint(2, 2))
        draft.contextMenuEvent(QContextMenuEvent(QContextMenuEvent.Mouse, QPoint(2, 2)))
        viewer._show_context_menu(QPoint(2, 2))
    QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
    assert [len(w.findChildren(QMenu)) for w in (editor, draft, viewer)] == [0, 0, 0]


def test_action_menu_navigation_frames(qtbot, monkeypatch):
    from PyQt5.QtCore import QPoint
    from PyQt5.QtTest import QTest

    from plugins.qt_frontend.utils.design_tokens import Animations
    from plugins.qt_frontend.widgets.rounded_menu import ActionMenu

    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    menu = ActionMenu()
    qtbot.addWidget(menu)
    first = menu.addAction("复制")
    second = menu.addAction("引用")
    menu.addSeparator()
    last = menu.addAction("导出")
    menu.popup(QPoint(0, 0))
    menu.setActiveAction(first)
    a = menu.actionGeometry(first).center().y()
    b = menu.actionGeometry(second).center().y()
    QTest.keyClick(menu, Qt.Key_Down)
    assert menu.activeAction() is second
    slide = menu._slide
    slide.setCurrentTime(35)
    middle = menu._mark_y
    assert a < middle < b
    assert not menu.grab().isNull()
    QTest.keyClick(menu, Qt.Key_Up)
    assert menu.activeAction() is first and menu._mark_y == middle
    slide.setCurrentTime(slide.duration())
    assert menu._mark_y == a
    menu.setActiveAction(last)
    assert not slide.state()
    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
    menu.setActiveAction(first)
    menu.setActiveAction(second)
    assert not slide.state() and menu._mark_y == b
    menu.hide()
    assert menu._mark_y is None and not slide.state()


def test_timeline_hit_testing_and_stale_preview(qtbot):
    from PyQt5.QtCore import QEvent, QPoint
    from PyQt5.QtGui import QMouseEvent
    from PyQt5.QtTest import QTest

    from plugins.qt_frontend.widgets.conversation_node_preview import ConversationNodePreview

    preview = ConversationNodePreview()
    qtbot.addWidget(preview)
    preview.resize(123, 8)
    preview.update_nodes([(str(i), "") for i in range(20000)])
    preview.show()
    clicked = []
    preview.nodeClicked.connect(clicked.append)
    move = QMouseEvent(QEvent.MouseMove, QPoint(115, 4), Qt.NoButton, Qt.NoButton, Qt.NoModifier)
    preview.mouseMoveEvent(move)
    assert preview._hovered_index == 19999
    assert preview._preview_tip.isVisible()
    # 没有中间移动事件也要按实际按下位置命中，间隙点击无动作。
    QTest.mouseClick(preview, Qt.LeftButton, pos=QPoint(107, 4))
    QTest.mouseClick(preview, Qt.LeftButton, pos=QPoint(93, 4))
    assert clicked == [19998]
    preview.clear_nodes()
    assert preview._preview_tip is None
