"""现行历史页的项目选择、折叠几何与宿主新建会话链路。保留迁移前回归用例编号。"""

from importlib import import_module
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from tests.main_window_source import method_module, method_path, method_source
from tests.widgets.history_web_harness import history as history

_ROOT = Path(__file__).resolve().parents[2]
_UI = _ROOT / "plugins" / "history-manager" / "ui"
_PLUGIN_INIT = _UI / "__init__.py"
_CARDS_MODULE = _ROOT / "plugins" / "qt_frontend" / "widgets" / "modules" / "system_cards_module.py"
_CSS = (_UI / "view.css").read_text(encoding="utf-8")
_PROJECT = "回归测试项目"
_NEW = "button(row('label','recent').querySelector('.label-actions'),'新建会话').click()"
_NEW_ROW = "button(row('project'),'新建会话').click()"


def _read(path):
    return path.read_text(encoding="utf-8")


def _menu(history, script):
    history.js(script)
    [(method, payload)] = history.js("calls.splice(0)")
    assert method == "menu"
    return payload


@pytest.fixture
def tree(history):
    history.refresh([{"project": _PROJECT, "session_id": str(i), "title": f"聊天{i}"} for i in range(4)])
    history.js("""
        const project = row('project');
        const toggleProject = () => project.querySelector('.project-name').click();
        const movingHeights = () => movingRows.map(r=>parseFloat(r.node.style['--fold-height']));
        const fold = () => folds.get(projectKey(project._item.id));
    """)
    return history


def test_floating_card_declares_min_width():
    """240px 的浮窗下限由分隔条统一分配，嵌入侧栏不受此下限约束。"""
    from plugins.qt_frontend.widgets import tab_manager_window as tm

    assert tm._LEFT_CARD_MIN_VISIBLE_WIDTH == 240
    base = tm._COLLAPSED_PANEL_WIDTH + tm._FRAME_PADDING_X
    window = SimpleNamespace(_splitter=SimpleNamespace(sizes=lambda: [base, 600, 240]))
    assert tm.TabManagerWindow._left_card_frame_target(window, 450) == base + 240


def test_project_panel_reuses_selector_card_with_all_entry(tree):
    assert "from .history_web_page import HistoryPage" in _read(_PLUGIN_INIT)
    tree.page.isVisible = lambda: True
    tree.page.open_project_selector()
    [(method, menu)] = tree.js("calls.splice(0)")
    assert method == "menu"
    assert menu["items"] == [
        {"label": "全部项目", "checked": True, "index": 0},
        None,
        {"label": _PROJECT, "checked": False, "index": 1},
    ]
    tree.page.collapse_project_selector()
    assert tree.js("calls") == []


def test_host_no_longer_owns_project_card():
    """宿主不再注册 / 持有项目选择卡片（迁移完成，避免双份 UI）"""
    for path in {method_path("__init__"), method_path("_open_project_selector_panel")}:
        source = _read(path)
        assert "_project_selector_card_content" not in source
        assert "self._project_selector_card" not in source
        assert "self._project_new_edit" not in source
    assert "_project_selector_card_content" not in _read(_CARDS_MODULE)


def test_host_project_icon_opens_plugin_panel(monkeypatch):
    """运行「选择项目」命令，确保已打开的浮动卡不会被再次切换关闭。"""
    from plugins.qt_frontend import dependencies
    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

    manager, service, commands = MagicMock(), MagicMock(), MagicMock()
    project = method_module("_open_project_selector_panel")
    monkeypatch.setattr(project.TabManagerWindow, "get_instance", lambda: manager)
    monkeypatch.setattr(dependencies, "engine_commands", lambda: commands)
    commands.has_command.return_value = False
    host = MagicMock(_function_command_handlers={})
    host._open_project_selector_panel = lambda: OpenAIChatToolWindow._open_project_selector_panel(host)
    host._history_service.return_value = service
    OpenAIChatToolWindow._register_system_card_commands(host)
    registered = {call.kwargs["name"]: call.kwargs["description"] for call in commands.register.call_args_list}
    assert registered["project_selector"] == "选择项目"
    select = host._function_command_handlers["project_selector"]
    service.visible_page.return_value = None
    select("")
    manager.open_workbench_history.assert_called_once_with()
    service.open_project_selector.assert_called_once_with()
    service.visible_page.return_value = object()
    select("")
    manager.open_workbench_history.assert_called_once_with()
    assert service.open_project_selector.call_count == 2
    OpenAIChatToolWindow._collapse_project_selector_panel(host)
    service.collapse_project_selector.assert_called_once_with()


def test_close_history_panel_hides_history_floating_card():
    """「新建会话 = 真切换」让位出口：隐藏左侧「历史会话」浮动卡

    历史页签让位（``_close_history_panel``）在历史页迁为左侧浮动卡后失效
    （工作台页签集合已无 history-manager 页，旧页签切换为 no-op）——本用例
    锁定让位动作走 registry 公开隐藏通道；旧页签切换保留兜底。
    """
    body = method_source("_close_history_panel")
    assert 'hide_floating_card_globally("history-manager")' in body
    assert "panel.apply_default_landing()" in body


def test_service_exposes_project_panel_entry():
    """插件服务门面暴露面板入口（宿主不直接调插件页私有方法）"""
    src = _read(_PLUGIN_INIT)
    for name in ("open_project_selector", "collapse_project_selector", "refresh_project_selector_data"):
        assert f"def {name}(self)" in src, f"HistoryService 缺少 {name}"


def test_web_page_provides_set_current_project(tree, window, monkeypatch):
    """显式切项目和团队同步都应通知已聚焦项目的历史页，前者还要能继续新建会话。"""
    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

    host, _, _ = window
    host._is_destroyed = False
    tree.page._filter = "本项目"
    changed = MagicMock(wraps=tree.page.set_current_project)
    monkeypatch.setattr(tree.page, "set_current_project", changed)
    monkeypatch.setattr(tree.page, "refresh", MagicMock())
    host._on_project_selected(_PROJECT)
    changed.assert_called_once_with(_PROJECT)
    assert tree.page._filter == _PROJECT
    host._create_new_session.assert_called_once_with(close_history=True, project_switch=True)
    changed.reset_mock()
    OpenAIChatToolWindow._apply_team_project(host, "团队项目")
    changed.assert_called_once_with("团队项目")
    assert tree.page._filter == "团队项目"
    host._create_new_session.assert_called_once()


def test_sub_tabs_own_first_row(tree):
    """归档切换独占底栏，搜索与筛选留在顶部，新建和导入不挤占切换行。"""
    assert tree.js("root.children.map(n=>n.className)") == ["tree-head", "search-info", "tree-body list", "tree-foot"]
    assert tree.js("foot.children.map(b=>b.title)") == ["已归档"]
    assert tree.js("head.children.slice(1).map(b=>b.title)") == ["按会话状态筛选", "项目纵览", "关闭"]
    tree.emit("data", tree.page.rpc_switch_tab("archived"))
    assert tree.js("foot.children.map(b=>b.title)") == ["全部聊天"]
    assert tree.js("search.querySelector('.hint').textContent") == "搜索归档"


def test_import_left_of_new_session_in_filter_row(tree):
    """项目区左侧菜单保留两种导入，右侧提供新建入口。"""
    controls = "row('label','projects').querySelector('.label-actions')"
    assert tree.js(f"{controls}.children.map(n=>n.title)") == ["筛选与整理项目", "新建项目"]
    menu = _menu(tree, f"{controls}.firstElementChild.click()")
    assert [item["label"] for item in menu["items"][-2:]] == ["导入项目包…", "导入会话 JSON…"]
    tree.emit("menu-choice", {"id": menu["id"], "index": menu["items"][-1]["index"]})
    assert tree.js("calls") == [["import_sessions", {}]]
    assert tree.js("row('label','recent').querySelector('.label-actions').lastChild.title") == "新建会话"


def test_filter_row_controls_are_enlarged(tree):
    """现行主题给工具按钮、筛选框和整行保留明确的点击区域。"""
    assert tree.js("rowHeight()") >= 32
    assert "height: var(--row-height)" in _CSS
    assert ".tree-head .search input { height: 28px;" in _CSS
    tool = _CSS.split("#root .tool {", 1)[1].split("}", 1)[0]
    assert "width: 22px;" in tool and "height: 22px;" in tool
    assert "flex: none;" in tool


def test_project_header_shows_full_name(history):
    name = "项目名很长但完整保留" * 10
    history.refresh([{"session_id": "s1", "project": name}])
    assert history.js("row('project').querySelector('.project-name').title") == name
    assert history.js("row('project').querySelector('.caption-text').textContent") == name
    assert history.js("row('project').querySelector('.caption-text').dataset.fade") == ""
    assert history.js("typeof row('project').onmouseenter") == "function"


@pytest.mark.parametrize(
    ("filtered", "action"), [(_PROJECT, ("switch", _PROJECT)), ("本项目", ("new",)), ("__all__", ("new",))]
)
def test_new_session_switches_to_filtered_project(tree, filtered, action):
    calls = []
    tree.api["project.read"] = {"current": lambda: "本项目"}
    tree.api["project.write"] = {"switch": lambda name: calls.append(("switch", name)) or True}
    tree.api["session.manage"] = {"new": lambda: calls.append(("new",)) or True}
    tree.emit("data", tree.page.rpc_filter_project(filtered))
    assert tree.dispatch(_NEW)["ok"]
    assert calls == [action]


def test_project_row_click_is_filter_only(tree):
    """在项目选择器中筛选只更新视图，不能误切窗口或新建会话。"""
    menu = _menu(tree, "menu(project,projectChoices())")
    switch = MagicMock()
    tree.api["project.write"] = {"switch": switch}
    tree.api["session.manage"] = {"new": switch}
    tree.emit("menu-choice", {"id": menu["id"], "index": 1})
    data = tree.dispatch("void 0")
    assert data["filter"] == _PROJECT
    switch.assert_not_called()
    tree.emit("data", data)
    assert tree.js("row('label','projects').querySelector('.reset-filter').textContent") == _PROJECT


def test_panel_expand_takes_full_height(tree):
    """选择器在独立浮层显示，不得向下挤压或替换会话列表。"""
    body = _CSS.split(".tree-body {", 1)[1].split("}", 1)[0]
    assert all(rule in body for rule in ("flex: 1", "min-height: 0", "overflow: auto"))
    tree.js("const mounted = nodes()")
    tree.page.isVisible = lambda: True
    tree.page.open_project_selector()
    assert tree.js("calls[0][0]") == "menu"
    assert tree.js("nodes().length===mounted.length && mounted.every((n,i)=>nodes()[i]===n)")


def test_panel_crossfade_total_comes_from_host_height(tree):
    """虚拟列表切页面时裁剪整个视口，目标高度只取实际可用高度。"""
    tree.page._preferences["layout"] = "merged"
    tree.refresh([{"session_id": str(i)} for i in range(150)])
    assert tree.js("list.isVirtual()")
    tree.js("""
        state.motion = true;
        host.clientHeight = 391;
        let frame;
        requestAnimationFrame = callback => {frame=callback;return 1};
        startTabExpand(list.items,rowHeight());
        frame(90);
    """)
    assert tree.js("tabCurtainView.style.height") == f"{round(391 * 0.75)}px"
    assert tree.js("tabCurtainView.style.overflow") == "hidden"
    tree.js("frame(180)")
    assert tree.js("tabCurtainView === null")
    assert not tree.js("host.querySelector('.viewport').style.height")


def test_panel_and_list_swap_via_crossfade(tree):
    """项目折叠启动后不瞬间摘掉原列表，最后一帧才移除已折叠成员。"""
    tree.js("state.motion = true; toggleProject()")
    assert tree.js("movingHeights()") == [32] * 4
    tree.js("stepFolds(75)")
    assert tree.js("movingHeights()") == [32, 0, 0, 0]
    assert tree.js("nodes().filter(n=>n._item.foldProject).length") == 4
    tree.js("stepFolds(150)")
    assert tree.js("nodes().filter(n=>n._item.foldProject).length") == 0
    assert tree.js("nodes().filter(n=>n._item.zone==='recent').length") == 4


def test_panel_is_clipping_shell_over_fixed_body(tree):
    tree.js("state.motion=true; toggleProject(); stepFolds(37)")
    assert tree.js("movingHeights().filter(h=>h>0 && h<rowHeight()).length") == 1
    assert "height: var(--fold-height);" in _CSS and "align-items: flex-start;" in _CSS
    assert ".list-item[data-folding] > * {" in _CSS
    children = _CSS.split(".list-item[data-folding] > * {", 1)[1].split("}", 1)[0]
    assert "height: var(--row-height);" in children
    assert "overflow: hidden;" in _CSS.split(".tree-body .list-item {", 1)[1].split("}", 1)[0]


def test_panel_height_driver_uses_fixed_height_not_maximum(tree):
    tree.js("state.motion=true; toggleProject(); stepFolds(50)")
    assert tree.js("movingRows.every(r=>!r.node.style.maxHeight)")
    assert tree.js("movingHeights()") == pytest.approx([32, 32 * 7 / 9, 0, 0])
    assert tree.js("movingRows.every(r=>r.node.getAttribute('data-folding')==='')")


def test_cross_driver_sets_both_ends_in_one_pass(tree):
    """用同一进度分配行高，边缘不得逐行取整积累误差。"""
    tree.js("state.motion=true; toggleProject()")
    for ms in range(1, 150, 7):
        tree.js(f"stepFolds({ms})")
        assert tree.js("movingRows.every(r=>r.project===fold())")
        assert sum(tree.js("movingHeights()")) == pytest.approx(128 * (1 - ms / 150) ** 2)


def test_panel_anim_interrupt_keeps_height_for_takeover(tree):
    tree.js("state.motion=true; toggleProject(); stepFolds(50)")
    before = tree.js("fold().value")
    assert 0 < before < 1
    assert tree.js("toggleProject(); fold().from") == before
    assert tree.js("fold().duration") == pytest.approx(150 * (1 - before))


def test_panel_release_clears_both_min_and_max(tree):
    tree.js("state.motion=true; toggleProject(); stepFolds(150); toggleProject(); stepFolds(150)")
    assert tree.js("movingRows.length === 0 && folds.size === 0")
    assert tree.js("""nodes().every(n=>!n.style.minHeight && !n.style.maxHeight &&
        !n.style['--fold-height'] && n.getAttribute('data-folding')===undefined)""")
    assert tree.js("nodes().filter(n=>n._item.foldProject).length") == 4


def test_project_header_is_visually_prominent(tree):
    assert ".tree-body .project-name { font-weight: 600; }" in _CSS
    assert ".tree-body .project.pointer-hover { background: var(--hover); }" in _CSS
    assert "transition: transform var(--dur-hover) var(--ease-hover);" in _CSS
    assert tree.js("project.querySelector('.folder-glyph').classList.contains('open')")
    tree.js("toggleProject()")
    assert tree.js("project.querySelector('.folder-glyph').classList.contains('folded')")
    assert tree.js("project.querySelector('.project-name').getAttribute('aria-expanded')") == "false"
    assert tree.js("folds.size") == 0  # 关闭动效应直接落到终值


def test_panel_crossfade_height_is_conserved_and_monotonic(tree):
    """逐帧双向推进实际 Web 动效，展开与收起始终只裁切边界行。"""
    tree.js("state.motion=true")
    for opening in (False, True):
        tree.js("toggleProject()")
        previous = 0 if opening else 128
        for frame in range(13):
            tree.js(f"stepFolds({150 * frame / 12})")
            heights = tree.js("""nodes().filter(n=>n._item.foldProject)
                .map(n=>parseFloat(n.style['--fold-height'] ?? rowHeight()))""")
            total = sum(heights)
            assert total >= previous if opening else total <= previous
            assert sum(0 < h < 32 for h in heights) <= 1
            progress = 1 - (1 - frame / 12) ** 2
            assert total == pytest.approx(128 * (progress if opening else 1 - progress))
            previous = total
        assert tree.js("nodes().filter(n=>n._item.foldProject).length") == (4 if opening else 0)


def test_project_list_stretch_added_once_not_per_row(tree, qtbot):
    """离屏显示实际 Qt 选择器。过滤前后行距一致，列表和面板同时收放。"""
    from PyQt5.QtCore import QPoint

    menus = import_module("plugins.history-manager.ui.tree_menu")
    entries = [{"label": f"项目{i:02}", "index": i} for i in range(20)]
    popup = menus.build_menu(tree.page, entries)
    assert isinstance(popup, menus.PickerPopup)
    popup._anchor = QPoint(5, 5)
    popup._reposition()
    popup.show()
    qtbot.waitUntil(popup.isVisible)
    height = popup.height()
    owner = tree.page.geometry()
    for i in range(9):
        rect = popup.list.visualItemRect(popup.list.item(i))
        assert rect.top() == i * popup._row_height
        assert rect.height() == popup._row_height
    popup.search.setText("项目03")
    assert popup.list.currentItem().text() == "项目03"
    assert popup.list.height() == popup._row_height + 2
    assert popup.height() < height
    popup.search.clear()
    assert popup.height() == height
    assert tree.page.geometry() == owner
    popup.close()


def test_project_row_swaps_archive_btn_for_new_session_and_more(tree):
    assert tree.js("project.querySelectorAll('.tool').map(n=>n.title)") == ["更多项目操作", "新建会话"]
    assert "display: none;" in _CSS.split(".project > .tool {", 1)[1].split("}", 1)[0]
    assert ".project:hover > .tool," in _CSS and ".project.pointer-hover > .tool," in _CSS
    assert "display: flex;" in _CSS.split(".project:focus-within > .tool {", 1)[1].split("}", 1)[0]


def test_more_menu_and_context_menu_share_builder(tree):
    menu = _menu(tree, "button(project,'更多项目操作').click()")
    context = _menu(tree, "project.oncontextmenu({clientX:1,clientY:2,preventDefault(){},stopPropagation(){}})")
    assert menu["items"] == context["items"]
    labels = [i["label"] for i in menu["items"] if i]
    assert ("在 Finder 中显示" if tree.js("state.finder") else "打开项目目录") in labels
    actions = [item["label"] for item in menu["items"][-1]["children"] if item]
    assert actions == ["复制项目路径", "导出项目包", "归档聊天", "移除项目"]


def test_row_new_session_targets_row_project(tree):
    tree.api["project.read"] = {"current": lambda: "本项目"}
    tree.api["session.manage"] = {"new": MagicMock()}
    targets = []
    tree.api["project.write"] = {"switch": lambda project: targets.append(project) or True}
    assert tree.dispatch(_NEW_ROW)["ok"]
    assert targets == [_PROJECT]
    tree.api["session.manage"]["new"].assert_not_called()


@pytest.fixture
def window(tree, monkeypatch):
    """驱动真实宿主能力与窗口动作，截断存储写入、窗口创建和工作目录切换。"""
    from plugins.qt_frontend import main_widget as main
    from plugins.qt_frontend.capabilities import history_core
    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry

    manager = MagicMock()
    monkeypatch.setattr(main.TabManagerWindow, "get_instance", lambda: manager)
    monkeypatch.setattr(method_module("_on_project_selected"), "base_state", MagicMock())
    registry = MagicMock()
    monkeypatch.setattr(UIPluginRegistry, "get_instance", lambda: registry)
    host = MagicMock(
        _is_streaming=False, _is_temp_scope=False, _current_project="本项目", _history_popup_card=tree.page
    )
    host.cfg.enable_tab_manager.value = False
    host._on_project_selected = lambda name: main.OpenAIChatToolWindow._on_project_selected(host, name)
    host._new_chat_action = lambda: main.OpenAIChatToolWindow._new_chat_action(host)
    host._close_history_panel = lambda: main.OpenAIChatToolWindow._close_history_panel(host)
    host._create_new_session.side_effect = lambda **kwargs: kwargs["close_history"] and host._close_history_panel()
    tree.api["session.manage"] = history_core._session_manage(host)
    tree.api["project.write"] = history_core._project_write(host)
    tree.api["project.read"] = {"current": lambda: host._current_project}
    return host, manager, registry.hide_floating_card_globally


def test_row_new_session_hides_history_card(tree, window):
    host, manager, hide = window
    assert tree.dispatch(_NEW_ROW)["ok"]
    host._create_new_session.assert_called_once_with(close_history=True, project_switch=True)
    hide.assert_called_once_with("history-manager")
    assert host._current_project == _PROJECT
    assert tree.page._filter == tree.web._FILTER_ALL
    hide.reset_mock()
    assert tree.dispatch(_NEW_ROW)["ok"]
    manager.enter_new_chat.assert_called_once_with(temp_scope=False)
    host._create_new_session.assert_called_once()
    hide.assert_called_once_with("history-manager")


def test_top_new_session_hides_history_card(tree, window):
    host, manager, hide = window
    assert tree.dispatch(_NEW)["ok"]
    manager.enter_new_chat.assert_called_once_with(temp_scope=False)
    host._create_new_session.assert_not_called()
    hide.assert_called_once_with("history-manager")


def test_project_row_buttons_real_widget(tree, monkeypatch, tmp_path):
    """从实际菜单选择打开目录。无根目录时提示，有目录时只能打开本行的目录。"""
    from plugins.qt_frontend import main_widget as main
    from plugins.qt_frontend.capabilities import history_core

    menus = import_module("plugins.history-manager.ui.tree_menu")
    host = MagicMock()
    host._on_open_project_folder = lambda name, path: main.OpenAIChatToolWindow._on_open_project_folder(
        host, name, path
    )
    tree.api["project.write"] = history_core._project_write(host)
    warning = MagicMock()
    opening = MagicMock(return_value=True)
    project = method_module("_on_open_project_folder")
    monkeypatch.setattr(project.InfoBar, "warning", warning)
    monkeypatch.setattr(project.QDesktopServices, "openUrl", opening)

    def choose(menu, _point):
        labels = [a.text() for a in menu.actions()]
        assert "更多操作" in labels
        return next(a for a in menu.actions() if a.text() in ("在 Finder 中显示", "打开项目目录"))

    monkeypatch.setattr(menus.QMenu, "exec_", choose)
    for roots in ({}, {_PROJECT: str(tmp_path)}):
        host.history_manager.openable_project_root.return_value = roots.get(_PROJECT, "")
        menu = _menu(tree, "button(project,'更多项目操作').click()")
        tree.page.rpc_menu(**menu)
        assert tree.dispatch("void 0")["ok"] == bool(roots)
        host.history_manager.openable_project_root.assert_called_with(_PROJECT)
        if not roots:
            warning.assert_called_once()
            assert warning.call_args.kwargs["title"] == "未设置项目目录"
            opening.assert_not_called()
    opening.assert_called_once()
    assert Path(opening.call_args.args[0].toLocalFile()) == tmp_path
    warning.assert_called_once()


def test_all_entry_row_has_no_row_buttons(tree):
    menu = _menu(tree, "menu(project,projectChoices())")
    assert menu["items"][0] == {"label": "全部项目", "checked": True, "index": 0}
    tree.emit("menu-choice", {"id": menu["id"], "index": 0})
    assert tree.js("calls") == [["filter_project", {"value": "__all__"}]]
    assert not tree.js("!!row('project','全部项目')")


def test_panel_takeover_from_mid_animation_does_not_jump(tree):
    tree.js("state.motion=true; toggleProject(); stepFolds(49)")
    old = tree.js("movingHeights()")
    assert 0 < sum(old) < 128
    tree.js("toggleProject(); stepFolds(0)")
    assert tree.js("movingHeights()") == pytest.approx(old)
    tree.js("stepFolds(20)")
    assert sum(tree.js("movingHeights()")) > sum(old)


def test_registered_history_retries_web_view_after_renderer_failure(qapp, monkeypatch):
    """浮窗与内嵌页共用插件工厂。引擎无法启动时保留同一页面，允许手动重试。"""
    from PyQt5.QtCore import QCoreApplication, QEvent, pyqtSignal
    from PyQt5.QtWidgets import QPushButton, QWidget

    from drifox_zero import sdk

    ui = import_module("plugins.history-manager.ui")
    web = import_module("plugins.history-manager.ui.history_web_page")
    base = import_module("plugins.history-manager.ui.webui.page")

    class View(QWidget):
        controlWheel = pyqtSignal()
        loadFinished = pyqtSignal(bool)
        renderProcessTerminated = pyqtSignal(int, int)

        def page(self):
            return self

        def setWebChannel(self, channel):
            self.channel = channel

        def setHtml(self, document):
            self.document = document

    registry = MagicMock()
    monkeypatch.setattr(sdk, "pool_for", lambda **kwargs: {})
    monkeypatch.setattr(base, "WebView", View)
    monkeypatch.setattr(web.HistoryPage, "_load_preferences", staticmethod(dict))
    ui.register_ui(registry)
    floating = registry["ui.slots"].call_args.kwargs
    service = registry.publish_service.call_args.args[2]
    assert floating["entry_id"] == "history-manager" and floating["container"] == "left"
    assert issubclass(floating["widget_class"], web.HistoryPage)
    page = service.create_page(context={"embedded": True})
    try:
        assert type(page) is floating["widget_class"]
        assert service.card is page and service.pages() == [page]
        page.isVisible = lambda: True
        for _ in range(page._MAX_RECOVERY_ATTEMPTS):
            view = page.view
            view.renderProcessTerminated.emit(1, 1)
            assert page.view is None and page._recovery_timer.isActive()
            page._recovery_timer.stop()
            page._retry_view()
            assert isinstance(page.view, View) and page.view is not view
        page.view.loadFinished.emit(False)
        assert page.view is None and page._recovery_placeholder is not None
        retry = page._recovery_placeholder.findChild(QPushButton)
        assert retry.text() == "重试"
        retry.click()
        assert page._recovery_placeholder is None and page._recovery_attempts == 0
        assert "function treeRows()" in page.view.document
        assert service.page is page
    finally:
        page.deleteLater()
        QCoreApplication.sendPostedEvents(page, QEvent.DeferredDelete)
    assert service.pages() == [] and service.card is None
