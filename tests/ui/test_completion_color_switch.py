"""补全中途切换外观，验证当前选择、检索词与滚动位置。"""

import pytest
from PyQt5.QtCore import Qt


@pytest.mark.ui
def test_active_mention_keeps_selection_across_themes(ui_app, qtbot, monkeypatch, tmp_path, ui_capture):
    from plugins.qt_frontend.utils import theme_mode
    from plugins.qt_frontend.utils.design_tokens import Colors
    from plugins.qt_frontend.utils.theme_refresh import ThemeRefreshCoordinator

    host = ui_app["chat_window"]
    qtbot.waitUntil(lambda: not host._initialization_in_progress, timeout=10000)
    for category in ("编辑器", "搜索", "侧边栏", "工作台"):
        group = tmp_path / category
        group.mkdir()
        for item in ("交互", "配置", "回归", "布局", "性能", "主题"):
            (group / f"{category}界面{item}.md").touch()
    monkeypatch.setattr(host, "_get_current_workdir", lambda: str(tmp_path))
    initial_mode = theme_mode.current_mode()

    def change(mode):
        epoch = ThemeRefreshCoordinator.get_appearance_epoch()
        theme_mode.set_mode(mode, save=False)
        qtbot.waitUntil(lambda: ThemeRefreshCoordinator.get_appearance_epoch() > epoch)

    edit = host.input_area
    try:
        host._create_new_session()
        edit.clear()
        edit.setFocus()
        qtbot.keyClick(edit, Qt.Key.Key_At)
        edit.insertPlainText("界面")
        card = host._file_mention_card
        qtbot.waitUntil(lambda: card.isVisible() and not card._cache_dirty and len(card._filtered_items) >= 24)
        qtbot.keyClick(edit, Qt.Key.Key_End)
        bar = card._scroll_area.verticalScrollBar()
        qtbot.waitUntil(lambda: bar.value() > 0)
        index, pos = card._selected_index, bar.value()
        for mode in ("dark", "light"):
            change(mode)
            assert card.isVisible() and card._selected_index == index
            row = card._item_widgets[index - card._window_start]
            assert row._selected and row._path_label._hl_query == "界面"
            assert Colors.TEXT_PRIMARY in row._path_label.styleSheet()
            assert edit.toPlainText() == "@界面"
            ui_capture(card, f"mention-{mode}", delay=160)
            assert bar.value() == pos
    finally:
        edit.clear()
        host._on_at_dismissed()
        change(initial_mode)
