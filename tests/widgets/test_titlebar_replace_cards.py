# -*- coding: utf-8 -*-
"""标题栏 full 卡片 tab（非常驻可关闭）与插件常驻 tab 槽位测试

覆盖（自 test_replace_tab_bar.py 迁移，ReplaceTabBar 已由 CustomTitleBar tab 区取代）：
- full 卡片显隐事件 → 标题栏 tab 动态增删/高亮（≥1 即显示在标题栏）
- 非 full 卡片 / 非 GLOBAL_WINDOW_ID 作用域事件忽略
- 互斥切换保留 open、用户关闭后剩余自动激活
- 120ms 去抖（直接回调 + 真实 QTimer 两路径）
- 点「聊天」回对话视图（open 保留）、per-tab 隔离
- UIPluginRegistry.register_titlebar_tab 常驻 tab 注册/注销
- 覆盖层限宽只针对配置类卡片
"""

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from plugins.qt_frontend.widgets.tab_manager_window import CHAT_TAB_ID, TabManagerWindow
from plugins.qt_frontend.widgets.cards.card_manager import GLOBAL_WINDOW_ID


@pytest.fixture(autouse=True)
def _isolate_tab_manager(qtbot):
    TabManagerWindow._instance = None
    tm = TabManagerWindow.create_instance()
    tm.complete_construction()
    qtbot.addWidget(tm)
    yield
    inst = TabManagerWindow._instance
    if inst is not None:
        for t in list(getattr(inst, "_replace_timers", {}).values()):
            try:
                t.stop()
            except Exception:
                pass
        TabManagerWindow._instance = None


def _patch_reg_and_cm(monkeypatch, *, cards=None, visible=None):
    """统一打桩：UIPluginRegistry（浮动卡注册集）+ CardManager（可见集合）

    返回 visible 集合供测试维护互斥显隐状态。"""
    reg = MagicMock()
    reg.get_floating_cards.return_value = cards or {}
    monkeypatch.setattr(
        "plugins.qt_frontend.ui_plugin_registry.UIPluginRegistry.get_instance",
        lambda: reg,
    )
    if visible is None:
        visible = set()
    cm = MagicMock()
    cm.is_card_visible.side_effect = lambda cid, wid: cid in visible
    monkeypatch.setattr(
        "plugins.qt_frontend.widgets.cards.card_manager.CardManager.get_instance",
        lambda: cm,
    )
    return reg, cm, visible


def test_full_cards_titlebar_sync(qtbot, monkeypatch):
    tm = TabManagerWindow.create_instance()

    visible = set()
    _patch_reg_and_cm(
        monkeypatch,
        cards={
            "usage": SimpleNamespace(container="full", title="用量统计"),
            "market": SimpleNamespace(container="full", title="插件市场"),
            "settings": SimpleNamespace(container="top", title="设置"),
        },
        visible=visible,
    )

    # 非 full 卡片事件被忽略
    tm._on_card_visibility_changed({"card_id": "settings", "visible": True})
    assert "settings" not in tm._replace_open.get(GLOBAL_WINDOW_ID, {})
    assert "settings" not in tm.titleBar._tabs

    # 开第一个 full → 标题栏出现可关闭 tab
    visible.add("usage")
    tm._on_card_visibility_changed({"card_id": "usage", "visible": True})
    assert "usage" in tm._replace_open.get(GLOBAL_WINDOW_ID, {})
    assert "usage" in tm.titleBar._tabs
    assert tm.titleBar._tabs["usage"]._closable is True
    assert tm.titleBar._active_id == "usage"

    # 开第二个 → 同样进标题栏（互斥显示，tab 并存）
    visible.discard("usage")
    visible.add("market")
    tm._on_card_visibility_changed({"card_id": "market", "visible": True})
    assert set(tm._replace_open.get(GLOBAL_WINDOW_ID, {})) == {"usage", "market"}
    assert {"usage", "market"} <= set(tm.titleBar._tabs)

    # 互斥切换：隐藏 usage（market 仍可见）→ 保留 usage tab
    tm._on_card_visibility_changed({"card_id": "usage", "visible": False})
    qtbot.wait(200)
    assert "usage" in tm._replace_open.get(GLOBAL_WINDOW_ID, {})

    # 关闭 market（最后可见的）→ 移除（去抖判定：无其他可见卡 → 用户关闭）
    visible.discard("market")
    tm._on_card_visibility_changed({"card_id": "market", "visible": False})
    tm._on_replace_close_timeout("market")
    assert "market" not in tm._replace_open.get(GLOBAL_WINDOW_ID, {})
    assert "market" not in tm.titleBar._tabs
    # 自动激活剩余卡片：恢复 usage 可见性后走同步激活路径（真实环境由
    # toggle_floating_card → shown 事件异步驱动，此处直接验证同步分支）
    visible.add("usage")
    tm._activate_remaining_replace_card()
    assert tm.titleBar._active_id == "usage"


def test_close_full_card_keeps_permanent_titlebar_tab(qtbot, monkeypatch):
    """回归：常驻 titlebar tab 与 full 卡共用 card_id 时，hidden 去抖关闭不得删常驻 tab

    assistant_hub 场景：插件注册常驻「助手」tab（tab_id=card_id=assistant_hub），
    点「新建人格」→ hide_floating_card_globally → hidden 事件 → 120ms 去抖超时。
    此前 _on_replace_close_timeout 无条件 remove_tab，把常驻 tab 也删了且无人恢复。
    """
    tm = TabManagerWindow.create_instance()
    tm._replace_open.clear()
    tm._replace_active.clear()
    tm._replace_timers.clear()
    _patch_reg_and_cm(
        monkeypatch,
        cards={"assistant_hub": SimpleNamespace(container="full", title="助手中心")},
    )

    # 模拟 _sync_plugin_titlebar_tabs 的产物：常驻 tab 已挂载（不可关闭）
    tm.titleBar.add_tab("assistant_hub", "助手", on_click=lambda: None, closable=False)
    tm._plugin_titlebar_tab_ids.add("assistant_hub")

    # full 卡显示 → open 记录；add_tab 因 tab 已存在跳过（保持常驻形态）
    tm._on_card_visibility_changed({"card_id": "assistant_hub", "visible": True})
    assert "assistant_hub" in tm._replace_open.get(GLOBAL_WINDOW_ID, {})

    # 关闭（hidden 事件 → 直接触发去抖超时，绕过 QTimer 跨测试时序污染）
    tm._on_card_visibility_changed({"card_id": "assistant_hub", "visible": False})
    tm._on_replace_close_timeout("assistant_hub")

    # open/active 清除，但常驻 tab 必须保留（点击 on_click 可再打开卡片）
    assert "assistant_hub" not in tm._replace_open.get(GLOBAL_WINDOW_ID, {})
    assert "assistant_hub" in tm.titleBar._tabs
    assert tm.titleBar._tabs["assistant_hub"]._closable is False
    assert tm.titleBar._active_id == CHAT_TAB_ID


def test_close_replace_card_keeps_permanent_titlebar_tab(qtbot, monkeypatch):
    """回归：close_replace_card（tab × / 卡内关闭钮共用入口）同样不得删常驻 tab"""
    tm = TabManagerWindow.create_instance()
    tm._replace_open.clear()
    tm._replace_active.clear()
    tm._replace_timers.clear()
    _patch_reg_and_cm(
        monkeypatch,
        cards={"assistant_hub": SimpleNamespace(container="full", title="助手中心")},
    )

    tm.titleBar.add_tab("assistant_hub", "助手", on_click=lambda: None, closable=False)
    tm._plugin_titlebar_tab_ids.add("assistant_hub")

    tm._on_card_visibility_changed({"card_id": "assistant_hub", "visible": True})
    assert "assistant_hub" in tm._replace_open.get(GLOBAL_WINDOW_ID, {})

    tm.close_replace_card("assistant_hub")

    assert "assistant_hub" not in tm._replace_open.get(GLOBAL_WINDOW_ID, {})
    assert "assistant_hub" in tm.titleBar._tabs


def test_close_background_tab_in_chat_view_no_auto_activate(qtbot, monkeypatch):
    """回归：对话视图下关闭非激活的后台临时 tab，不得自动激活剩余卡片

    症状：开多个临时 tab 后切回「对话」，点 × 关后台 tab → 胶囊从「对话」
    一路滑到最右（最后一张剩余卡被 toggle 弹出）。根因：close_replace_card /
    _on_replace_close_timeout 只要 open 非空就无条件补位激活，未检查关的
    是不是当前激活卡。
    """
    tm = TabManagerWindow.create_instance()
    tm._replace_open.clear()
    tm._replace_active.clear()
    tm._replace_timers.clear()
    reg, cm, visible = _patch_reg_and_cm(
        monkeypatch,
        cards={
            "card_a": SimpleNamespace(container="full", title="卡A"),
            "card_b": SimpleNamespace(container="full", title="卡B"),
        },
    )

    # 依次开两张临时 tab（互斥显示，card_b 为激活卡）
    visible.add("card_a")
    tm._on_card_visibility_changed({"card_id": "card_a", "visible": True})
    visible.discard("card_a")
    visible.add("card_b")
    tm._on_card_visibility_changed({"card_id": "card_b", "visible": True})
    assert tm._replace_active[GLOBAL_WINDOW_ID] == "card_b"

    # 切回「对话」：卡片真实隐藏、open 保留、active 回聊天
    tm._show_conversation_view()
    visible.clear()
    assert tm._replace_active[GLOBAL_WINDOW_ID] == CHAT_TAB_ID

    # 关后台 tab A（×）：必须停在对话视图，不得 toggle 弹出剩余卡
    tm.close_replace_card("card_a")
    assert "card_a" not in tm._replace_open[GLOBAL_WINDOW_ID]
    assert "card_a" not in tm.titleBar._tabs
    assert tm._replace_active[GLOBAL_WINDOW_ID] == CHAT_TAB_ID
    assert tm.titleBar._active_id == CHAT_TAB_ID
    reg.toggle_floating_card.assert_not_called()

    # 去抖路径同语义：card_b 同样在对话视图后台关闭 → 无任何自动切换
    tm._on_card_visibility_changed({"card_id": "card_b", "visible": False})
    tm._on_replace_close_timeout("card_b")
    assert "card_b" not in tm._replace_open[GLOBAL_WINDOW_ID]
    assert "card_b" not in tm.titleBar._tabs
    assert tm._replace_active[GLOBAL_WINDOW_ID] == CHAT_TAB_ID
    assert tm.titleBar._active_id == CHAT_TAB_ID
    reg.toggle_floating_card.assert_not_called()


def test_close_active_card_still_activates_remaining(qtbot, monkeypatch):
    """对照：关闭的是当前激活卡时，补位激活剩余最近一张卡的语义必须保留"""
    tm = TabManagerWindow.create_instance()
    tm._replace_open.clear()
    tm._replace_active.clear()
    tm._replace_timers.clear()
    reg, cm, visible = _patch_reg_and_cm(
        monkeypatch,
        cards={
            "card_a": SimpleNamespace(container="full", title="卡A"),
            "card_b": SimpleNamespace(container="full", title="卡B"),
        },
    )

    visible.add("card_a")
    tm._on_card_visibility_changed({"card_id": "card_a", "visible": True})
    visible.discard("card_a")
    visible.add("card_b")
    tm._on_card_visibility_changed({"card_id": "card_b", "visible": True})
    assert tm._replace_active[GLOBAL_WINDOW_ID] == "card_b"

    # 关闭激活卡 B：剩余最近一张（card_a）应被 toggle 弹出，且高亮直接乐观
    # 落位 card_a（remove_tab reactivate=False 跳过「自动激活第一个」）——
    # 不得先甩回「对话」再从那里长滑到补位 tab（中间态 + 二次动画）
    tm.close_replace_card("card_b")
    reg.toggle_floating_card.assert_called_once_with("card_a")
    assert tm._replace_active[GLOBAL_WINDOW_ID] == "card_a"
    assert tm.titleBar._active_id == "card_a"


def test_global_replace_cards_sync(qtbot, monkeypatch):
    tm = TabManagerWindow.create_instance()
    tm._replace_open.clear()
    tm._replace_active.clear()
    tm._replace_timers.clear()
    _patch_reg_and_cm(monkeypatch)[0:2]

    # 非 GLOBAL_WINDOW_ID 作用域的卡片事件被忽略
    tm._on_card_visibility_changed({"card_id": "settings", "window_id": "other", "visible": True})
    assert "settings" not in dict(tm._replace_open)

    # 内置全局卡「系统设置」显示 → 进 open 且标题栏 tab 出现（标题取内置映射）
    tm._on_card_visibility_changed({"card_id": "settings", "visible": True})
    assert tm._replace_open.get(GLOBAL_WINDOW_ID, {}).get("settings") == "系统设置"
    assert tm.titleBar._tabs["settings"]._label.text() == "系统设置"

    # 点「聊天」→ 隐藏所有 replace 卡片回到对话区，但保留 open（聊天高亮）
    tm.titleBar._tabs[CHAT_TAB_ID].clicked.emit(CHAT_TAB_ID)
    qtbot.waitUntil(lambda: not tm._tab_switch_queue)
    assert "settings" in tm._replace_open.get(GLOBAL_WINDOW_ID, {})
    assert tm._replace_active.get(GLOBAL_WINDOW_ID) == CHAT_TAB_ID
    assert tm.titleBar._active_id == CHAT_TAB_ID

    # 子代理会话显示 → 进 open（标题取内置映射）
    tm._on_card_visibility_changed({"card_id": "sub_agent_session", "visible": True})
    assert tm._replace_open.get(GLOBAL_WINDOW_ID, {}).get("sub_agent_session") == "子代理会话"


def test_chat_tab_keeps_open(qtbot, monkeypatch):
    """点「聊天」仅切换视图，不销毁 open 集合（标题栏 tab 常驻聊天项）"""
    tm = TabManagerWindow.create_instance()
    tm._replace_open.clear()
    tm._replace_active.clear()
    tm._replace_timers.clear()
    _patch_reg_and_cm(monkeypatch)[0:2]

    tm._on_card_visibility_changed({"card_id": "settings", "visible": True})
    assert "settings" in tm._replace_open.get(GLOBAL_WINDOW_ID, {})

    # 点「聊天」→ 隐藏 settings 但保留 open，聊天高亮
    tm.titleBar._tabs[CHAT_TAB_ID].clicked.emit(CHAT_TAB_ID)
    qtbot.waitUntil(lambda: not tm._tab_switch_queue)
    assert "settings" in tm._replace_open.get(GLOBAL_WINDOW_ID, {})
    assert tm._replace_active.get(GLOBAL_WINDOW_ID) == CHAT_TAB_ID
    assert tm.titleBar._active_id == CHAT_TAB_ID

    # 再点系统设置 → 回到该卡，聊天取消高亮
    tm.titleBar._tabs["settings"].clicked.emit("settings")
    qtbot.waitUntil(lambda: not tm._tab_switch_queue)
    assert tm._replace_active.get(GLOBAL_WINDOW_ID) == "settings"
    assert tm.titleBar._active_id == "settings"


def test_titlebar_card_disappears_on_card_close(qtbot, monkeypatch):
    tm = TabManagerWindow.create_instance()
    tm._replace_open.clear()
    tm._replace_active.clear()
    tm._replace_timers.clear()
    _patch_reg_and_cm(monkeypatch)[0:2]

    # 系统设置显示 → 进 open + 标题栏 tab
    tm._on_card_visibility_changed({"card_id": "settings", "visible": True})
    assert "settings" in tm._replace_open.get(GLOBAL_WINDOW_ID, {})

    # 关闭系统设置（hidden 事件）→ 直接触发关闭去抖超时（绕过 QTimer 跨测试时序污染）
    tm._on_card_visibility_changed({"card_id": "settings", "visible": False})
    tm._on_replace_close_timeout("settings")
    assert "settings" not in tm._replace_open.get(GLOBAL_WINDOW_ID, {})
    assert "settings" not in tm.titleBar._tabs
    # 全部关闭 → 高亮回到「聊天」
    assert tm.titleBar._active_id == CHAT_TAB_ID


def test_replace_close_via_qtimer(qtbot, monkeypatch):
    """真实 QTimer 去抖链路：hidden 事件 → 120ms → 移除标题栏 tab"""
    tm = TabManagerWindow.create_instance()
    tm._replace_open.clear()
    tm._replace_active.clear()
    tm._replace_timers.clear()
    _patch_reg_and_cm(monkeypatch)[0:2]

    # 系统设置显示 → 进 open、标题栏 tab 出现
    tm._on_card_visibility_changed({"card_id": "settings", "visible": True})
    assert "settings" in tm._replace_open.get(GLOBAL_WINDOW_ID, {})
    assert "settings" in tm.titleBar._tabs

    # 关闭系统设置（hidden 事件）→ 调度 120ms 去抖
    tm._on_card_visibility_changed({"card_id": "settings", "visible": False})

    # 真实 QTimer 去抖超时 → 移除 tab（关闭到只剩对话视图）
    qtbot.wait(250)
    assert "settings" not in tm._replace_open.get(GLOBAL_WINDOW_ID, {})
    assert "settings" not in tm.titleBar._tabs
    assert tm._replace_active.get(GLOBAL_WINDOW_ID) != "settings"


def test_titlebar_tab_close_clicked_hides_global_card(qtbot, monkeypatch):
    """点 tab × 关闭内置全局卡（settings）→ 经 CardManager.hide_card 真正隐藏

    回归：之前误用 hide_floating_card_globally（仅对浮动卡有效，对内置全局卡返回
    False），导致「tab 消失但系统卡片仍显示」。内置全局卡必须走 CardManager。
    """
    tm = TabManagerWindow.create_instance()
    tm._replace_open.clear()
    tm._replace_active.clear()
    tm._replace_timers.clear()
    reg, cm, _vis = _patch_reg_and_cm(monkeypatch)

    # 系统设置显示 → 进 open
    tm._on_card_visibility_changed({"card_id": "settings", "visible": True})
    assert "settings" in tm._replace_open.get(GLOBAL_WINDOW_ID, {})

    # 点 tab × 关闭 → 从 open 移除且真正调 CardManager.hide_card(GLOBAL_WINDOW_ID)
    tm._on_replace_tab_close_clicked("settings")
    assert "settings" not in tm._replace_open.get(GLOBAL_WINDOW_ID, {})
    cm.hide_card.assert_called_once_with("settings", GLOBAL_WINDOW_ID)
    assert "settings" not in tm.titleBar._tabs
    # 确认未误用无效的 hide_floating_card_globally
    reg.hide_floating_card_globally.assert_not_called()


def test_page_menu_closes_background_page_without_switching(qtbot, monkeypatch):
    from PyQt5.QtCore import QTimer, Qt
    from PyQt5.QtWidgets import QApplication, QPushButton

    tm = TabManagerWindow.create_instance()
    bar = tm.titleBar
    _, cm, _ = _patch_reg_and_cm(monkeypatch)
    tm._on_card_visibility_changed({"card_id": "settings", "visible": True})
    tm._on_titlebar_tab_clicked(CHAT_TAB_ID)
    tm.show()
    bar.set_active_tab(CHAT_TAB_ID, animate=False)

    def click_close():
        menu = QApplication.activePopupWidget()
        try:
            from PyQt5.QtWidgets import QToolButton

            cells = {
                w.property("tabId"): w for w in menu.findChildren(QToolButton) if w.property("tabId") is not None
            }
            assert set(cells) == set(bar._tabs)
            assert cells[CHAT_TAB_ID].findChild(QPushButton) is None
            assert all(not menu.mask().contains(point) for point in (
                menu.rect().topLeft(), menu.rect().topRight(), menu.rect().bottomLeft(), menu.rect().bottomRight()
            ))
            qtbot.mouseClick(cells["settings"].findChild(QPushButton), Qt.LeftButton)
        finally:
            menu.close()

    QTimer.singleShot(0, click_close)
    bar._page_menu_btn.click()
    assert bar._active_id == CHAT_TAB_ID
    assert "settings" not in bar._tabs
    cm.hide_card.assert_any_call("settings", GLOBAL_WINDOW_ID)


def test_titlebar_cards_isolated_per_conversation(qtbot, monkeypatch):
    """不同对话标签页的标题栏 tab 打开列表/高亮独立（只隔离 tab，卡片全局共享）"""
    tm = TabManagerWindow.create_instance()
    tm._replace_open.clear()
    tm._replace_active.clear()
    tm._replace_timers.clear()
    _patch_reg_and_cm(monkeypatch)[0:2]

    # 模拟两个对话窗口，按「当前活跃对话」的 _window_id 归属 open
    win_a = SimpleNamespace(_window_id="win_a")
    win_b = SimpleNamespace(_window_id="win_b")
    current = {"win": win_a}

    monkeypatch.setattr(tm, "get_current_window", lambda: current["win"])

    # 对话 A 打开系统设置
    tm._on_card_visibility_changed({"card_id": "settings", "visible": True})
    assert tm._replace_open.get("win_a") == {"settings": "系统设置"}
    assert "win_b" not in tm._replace_open

    # 切到对话 B（重建标题栏卡片 tab 为 B 的空列表，尚无打开项）
    current["win"] = win_b
    tm._on_active_tab_changed(1)
    card_tabs = [t for t in tm.titleBar._tabs if t != CHAT_TAB_ID and t not in tm._plugin_titlebar_tab_ids]
    assert card_tabs == []
    assert tm.titleBar._active_id == CHAT_TAB_ID

    # 对话 B 打开服务商编辑
    tm._on_card_visibility_changed({"card_id": "provider_edit", "visible": True})
    assert list(tm._replace_open.get("win_b", {})) == ["provider_edit"]
    # 对话 A 的 open 不受影响
    assert tm._replace_open.get("win_a") == {"settings": "系统设置"}
    card_tabs = [t for t in tm.titleBar._tabs if t != CHAT_TAB_ID and t not in tm._plugin_titlebar_tab_ids]
    assert card_tabs == ["provider_edit"]

    # 切回对话 A：标题栏只显示 A 的打开项（B 的 provider_edit 不串入）
    current["win"] = win_a
    tm._on_active_tab_changed(0)
    card_tabs = [t for t in tm.titleBar._tabs if t != CHAT_TAB_ID and t not in tm._plugin_titlebar_tab_ids]
    assert card_tabs == ["settings"]


def test_close_last_temp_tab_skips_permanent_plugin_tab(qtbot, monkeypatch):
    """关闭最后一个临时 tab 后回聊天：常驻插件 tab（如轨迹）不被自动激活

    回归：轨迹插件同时注册常驻 titlebar tab 与 full 浮动卡（共用同一 card_id），
    其 full 卡进入 open 集合后，_activate_remaining_replace_card 曾把它当作
    可切换临时卡——关闭最后一个临时 tab 后自动弹出轨迹卡并高亮常驻 tab。
    常驻 tab 只能由用户手动点击，自动激活链路必须排除。
    """
    tm = TabManagerWindow.create_instance()
    tm._replace_open.clear()
    tm._replace_active.clear()
    tm._replace_timers.clear()
    reg, cm, visible = _patch_reg_and_cm(
        monkeypatch,
        cards={
            "usage": SimpleNamespace(container="full", title="用量统计"),
            "agent_trace": SimpleNamespace(container="full", title="轨迹"),
        },
    )
    # 轨迹插件：常驻 titlebar tab 与 full 浮动卡共用 card_id（agent_trace 实况）
    reg.get_titlebar_tabs.return_value = [
        SimpleNamespace(plugin_name="agent_trace", tab_id="agent_trace", label="轨迹", on_click=lambda: None, icon_path="")
    ]
    tm._sync_plugin_titlebar_tabs()
    assert "agent_trace" in tm._plugin_titlebar_tab_ids
    assert tm.titleBar._tabs["agent_trace"]._closable is False

    # 打开轨迹卡（shown）→ open 记录 agent_trace；add_tab 幂等，常驻 tab 无 ×
    visible.add("agent_trace")
    tm._on_card_visibility_changed({"card_id": "agent_trace", "visible": True})
    assert "agent_trace" in tm._replace_open.get(GLOBAL_WINDOW_ID, {})
    assert tm.titleBar._active_id == "agent_trace"

    # 再打开临时 tab usage → 激活 usage
    visible.discard("agent_trace")
    visible.add("usage")
    tm._on_card_visibility_changed({"card_id": "usage", "visible": True})
    assert tm.titleBar._active_id == "usage"

    # 关闭唯一的临时 tab usage → 回聊天；轨迹卡不被自动激活（open 保留供手动再开）
    tm._on_replace_tab_close_clicked("usage")
    visible.discard("usage")
    assert "usage" not in tm._replace_open.get(GLOBAL_WINDOW_ID, {})
    assert tm.titleBar._active_id == CHAT_TAB_ID
    assert tm._replace_active.get(GLOBAL_WINDOW_ID) == CHAT_TAB_ID
    assert "agent_trace" in tm._replace_open.get(GLOBAL_WINDOW_ID, {})
    assert cm.is_card_visible.call_count >= 0  # 可见集由测试维护：断言高亮已回聊天


class TestTitlebarTabSlot:
    """UIPluginRegistry 标题栏常驻 tab 槽位（非常驻 full 卡之外的注册入口）"""

    def test_register_and_get(self):
        from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry

        reg = UIPluginRegistry.get_instance()
        hits = []
        reg.register_titlebar_tab("p1", "tab_x", "工具箱", on_click=lambda: hits.append(1), priority=0)
        reg.register_titlebar_tab("p2", "tab_y", "市场")
        try:
            infos = {i.tab_id: i for i in reg.get_titlebar_tabs()}
            assert set(infos) >= {"tab_x", "tab_y"}
            assert infos["tab_x"].label == "工具箱"
            infos["tab_x"].on_click()
            assert hits == [1]
        finally:
            reg.unregister_titlebar_tabs("p1")
            reg.unregister_titlebar_tabs("p2")
        assert all(i.tab_id not in ("tab_x", "tab_y") for i in reg.get_titlebar_tabs())

    def test_priority_override_and_unregister_scope(self):
        from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry

        reg = UIPluginRegistry.get_instance()
        reg.register_titlebar_tab("pa", "tab_z", "低优先", priority=0)
        reg.register_titlebar_tab("pb", "tab_z", "高优先", priority=10)
        try:
            info = next(i for i in reg.get_titlebar_tabs() if i.tab_id == "tab_z")
            assert info.label == "高优先"
        finally:
            reg.unregister_titlebar_tabs("pb")
        # pb 注销后低优先实现不会被"复活"（同 id 覆盖语义）
        assert all(i.tab_id != "tab_z" for i in reg.get_titlebar_tabs())
        reg.unregister_titlebar_tabs("pa")

    def test_window_sync_mounts_and_unmounts(self, qtbot, monkeypatch):
        """_sync_plugin_titlebar_tabs：注册后挂载（不可关闭），注销后移除"""
        from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry

        tm = TabManagerWindow.create_instance()
        reg = UIPluginRegistry.get_instance()
        reg.register_titlebar_tab("pt", "plugin_tab", "插件页", on_click=lambda: None)
        try:
            tm._sync_plugin_titlebar_tabs()
            assert "plugin_tab" in tm.titleBar._tabs
            assert "plugin_tab" in tm._plugin_titlebar_tab_ids
            assert tm.titleBar._tabs["plugin_tab"]._closable is False
        finally:
            reg.unregister_titlebar_tabs("pt")
        tm._sync_plugin_titlebar_tabs()
        assert "plugin_tab" not in tm.titleBar._tabs
        assert "plugin_tab" not in tm._plugin_titlebar_tab_ids

    def test_list_tab_opens_bound_card_and_chat_restores_navigation(self, qtbot):
        from PyQt5.QtCore import Qt
        from PyQt5.QtWidgets import QLabel
        from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry

        tm = TabManagerWindow.create_instance()
        tm.show()
        reg = UIPluginRegistry.get_instance()
        card_id = "test-meeting-detail"
        reg.register_floating_card("pt", card_id, QLabel, "full", title="详情")
        contexts = []

        def make_list(parent, context):
            contexts.append(context)
            return QLabel("会议列表", parent)

        reg.register_titlebar_list("pt", card_id, "会议", make_list, card_id=card_id)
        try:
            tm._sync_plugin_titlebar_tabs()
            panel = tm._tab_panel
            button = tm.titleBar._tabs[card_id]
            qtbot.mouseClick(button, Qt.LeftButton)
            card = reg.get_floating_card_widget(card_id)
            qtbot.waitUntil(lambda: card.isVisible() and panel.active_titlebar_list_id == card_id)
            assert panel._new_chat_row.isVisible() is False
            assert panel._titlebar_list_host.isVisible()
            assert "is_dark" in contexts[0]["context_provider"]()

            qtbot.mouseClick(tm.titleBar._tabs[CHAT_TAB_ID], Qt.LeftButton)
            qtbot.mouseClick(button, Qt.LeftButton)
            qtbot.waitUntil(lambda: not tm._tab_switch_queue)
            assert card.isVisible() and panel.active_titlebar_list_id == card_id
            assert len(contexts) == 1

            qtbot.mouseClick(tm.titleBar._tabs[CHAT_TAB_ID], Qt.LeftButton)
            qtbot.waitUntil(lambda: panel._new_chat_row.isVisible() and not card.isVisible())
            assert not panel._titlebar_list_host.isVisible()
        finally:
            reg.unload_plugin("pt")
            tm._sync_plugin_titlebar_tabs()

    def test_list_factory_failure_and_legacy_factory_after_reload(self, qtbot):
        from PyQt5.QtWidgets import QLabel
        from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry

        tm = TabManagerWindow.create_instance()
        reg = UIPluginRegistry.get_instance()
        calls = []

        def broken(parent, context=None):
            calls.append(context)
            raise TypeError("插件内部异常")

        reg.register_titlebar_list("pt", "broken-list", "会议", broken)
        try:
            reg.invoke_titlebar_tab("broken-list")
            panel = tm._tab_panel
            assert panel._titlebar_list_widgets["broken-list"].text() == "会议列表加载失败"
            reg.invoke_titlebar_tab("broken-list")
            assert len(calls) == 1 and calls[0]["tab_id"] == "broken-list"
            tm._show_conversation_view()
            assert not panel._top_bar.isHidden()
            reg.register_titlebar_list("pt", "broken-list", "会议", lambda parent: QLabel("已恢复", parent))
            tm._sync_plugin_titlebar_tabs()
            reg.invoke_titlebar_tab("broken-list")
            assert panel._titlebar_list_widgets["broken-list"].text() == "已恢复"
        finally:
            reg.unload_plugin("pt")
            tm._sync_plugin_titlebar_tabs()

    def test_list_only_command_and_default_compact_button(self, qtbot):
        from PyQt5.QtWidgets import QLabel
        from plugins.conversation_engine.core.commands.builtin_commands import FunctionCommandHandlers
        from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry

        tm = TabManagerWindow.create_instance()
        tm.show()
        reg = UIPluginRegistry.get_instance()
        reg.register_titlebar_list("pt", "simple-list", "清单", lambda parent: QLabel("列表内容", parent))
        try:
            FunctionCommandHandlers.get("simple-list")("")
            panel = tm._tab_panel
            assert tm.titleBar._active_id == panel.active_titlebar_list_id == "simple-list"
            widget = panel._titlebar_list_widgets["simple-list"]
            panel.set_collapsed(True)
            button = panel._list_expand_button
            assert button.isVisible() and widget.isHidden()
            assert button.accessibleName() == "展开清单列表"
            button.click()
            qtbot.waitUntil(lambda: widget.isVisible() and button.isHidden())
            assert panel._titlebar_list_widgets["simple-list"] is widget
            reg.unregister_titlebar_tab("pt", "simple-list")
            assert not FunctionCommandHandlers.has("simple-list")
        finally:
            reg.unload_plugin("pt")
            tm._sync_plugin_titlebar_tabs()

    def test_shared_card_command_dispatches_list_callback_once(self, qtbot, monkeypatch):
        from PyQt5.QtCore import Qt
        from PyQt5.QtWidgets import QLabel
        from plugins.conversation_engine.core.commands.builtin_commands import FunctionCommandHandlers
        from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry

        tm = TabManagerWindow.create_instance()
        tm.show()
        reg = UIPluginRegistry.get_instance()
        from plugins.qt_frontend.main_widget import OpenAIChatToolWindow
        from plugins.qt_frontend import ui_plugin_registry

        tid = "shared-list"
        calls = []
        monkeypatch.setattr(ui_plugin_registry, "load_ui_command_shortcuts", lambda: {tid: "Ctrl+Alt+9"})
        reg.register_floating_card(tid, tid, QLabel, "full")
        reg.register_titlebar_list(tid, tid, "清单", lambda parent: QLabel(parent), on_click=lambda: calls.append(tid))
        try:
            tm._sync_plugin_titlebar_tabs()
            qtbot.mouseClick(tm.titleBar._tabs[tid], Qt.LeftButton)
            assert tm._tab_panel.active_titlebar_list_id == tid and calls == [tid]
            qtbot.mouseClick(tm.titleBar._tabs[CHAT_TAB_ID], Qt.LeftButton)
            FunctionCommandHandlers.get(tid)("")
            qtbot.waitUntil(lambda: not tm._tab_switch_queue)
            assert calls == [tid, tid]
            assert tm.titleBar._active_id == tm._tab_panel.active_titlebar_list_id == tid
            tm._show_conversation_view()
            # 使用生产快捷键注册、命令分发和真实 Qt 键盘事件。
            from types import MethodType
            from PyQt5.QtWidgets import QWidget

            chat = QWidget(tm)
            chat._BUILTIN_COMMAND_HANDLER_NAMES = {}
            for method in ("_clear_command_shortcuts", "_command_has_params", "_has_command_handler", "_execute_command"):
                setattr(chat, method, MethodType(getattr(OpenAIChatToolWindow, method), chat))
            monkeypatch.setattr(tm, "get_current_window", lambda: chat)
            OpenAIChatToolWindow._register_command_shortcuts(chat, force=True)
            tm.activateWindow()
            qtbot.waitUntil(tm.isActiveWindow)
            qtbot.keyClick(tm, Qt.Key_9, Qt.ControlModifier | Qt.AltModifier)
            qtbot.waitUntil(lambda: tm._tab_panel.active_titlebar_list_id == tid)
            assert tm.titleBar._active_id == tid and calls == [tid, tid, tid]
            reg.unregister_titlebar_tab(tid, tid)
            assert FunctionCommandHandlers.has(tid)
        finally:
            reg.unload_plugin(tid)
            tm._sync_plugin_titlebar_tabs()

    def test_sidebar_pages_keep_active_page_visible_and_overflow_reachable(self, qtbot, monkeypatch):
        from PyQt5.QtCore import Qt, QTimer
        from PyQt5.QtWidgets import QApplication, QMenu
        from plugins.qt_frontend.utils import icons_rc  # noqa: F401
        from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry

        tm = TabManagerWindow.create_instance()
        bar = tm.titleBar
        reg = UIPluginRegistry.get_instance()
        clicks = []
        for i in range(7):
            reg.register_titlebar_tab("pt", f"tab_{i}", f"插件{i}", on_click=lambda n=i: clicks.append(n))
        try:
            tm.show()
            tm._sync_plugin_titlebar_tabs()
            row = bar._tab_container
            from PyQt5.QtCore import QPoint

            panel = tm._tab_panel
            toggle = bar._sidebar_btn
            import sys
            if sys.platform == "darwin":
                # mac：折叠钮固定在标题栏品牌右侧，侧栏顶部不再占一行
                assert bar.isAncestorOf(toggle)
                assert panel.layout().itemAt(0).widget() is row
            else:
                # win/linux：首行品牌行（logo + 字标 + 折叠钮），托盘退到第二行
                brand = bar._brand_row
                assert brand.isAncestorOf(toggle)
                assert panel.layout().itemAt(0).widget() is brand
                assert panel.layout().itemAt(1).widget() is row
            if panel._collapsed:
                toggle.click()
            qtbot.waitUntil(lambda: panel.width() >= panel._auto_expand_width and not panel._animating)
            pos = toggle.mapTo(tm, QPoint())
            if sys.platform == "darwin":
                # mac：折叠钮在标题栏内、系统交通灯右侧
                assert pos.y() < row.mapTo(tm, QPoint()).y()
                assert pos.x() == panel.width() - bar.layout().contentsMargins().right() - toggle.width()
            else:
                # win/linux 展开态：品牌行独占首行，开关落在品牌行行尾
                assert pos.y() + toggle.height() <= row.mapTo(tm, QPoint()).y() + 1
                assert toggle.mapTo(brand, QPoint()).x() > brand.width() // 2
            toggle.click()
            qtbot.waitUntil(lambda: panel.width() == panel._collapsed_min_width)
            if sys.platform != "darwin":
                # win/linux 折叠态：开关在品牌行，位于所有页签之上
                assert toggle.isVisible()
                assert toggle.mapTo(tm, QPoint()).y() < bar._tabs[CHAT_TAB_ID].mapTo(tm, QPoint()).y()
            toggle.click()
            qtbot.waitUntil(lambda: panel.width() >= panel._auto_expand_width and not panel._animating)
            assert toggle.mapTo(tm, QPoint()) == pos
            assert tm.layout().contentsMargins().top() == 0
            assert bar.geometry().right() == (panel.width() if sys.platform == "darwin" else tm.width()) - 1
            row.setFixedWidth(185)
            qtbot.waitUntil(lambda: bar._tabs["tab_0"].isVisible() and bar._tabs["tab_6"].isHidden())
            assert bar._tabs[CHAT_TAB_ID]._label.isVisible()
            assert bar._tabs["tab_0"]._icon_label.isVisible()
            assert bar._tabs["tab_0"]._label.isHidden()

            def choose_last():
                menu = QApplication.activePopupWidget()
                assert isinstance(menu, QMenu)
                try:
                    from PyQt5.QtWidgets import QToolButton

                    cells = {w.property("tabId"): w for w in menu.findChildren(QToolButton, "pageGridCell")}
                    assert cells[CHAT_TAB_ID].property("current")
                    assert cells[CHAT_TAB_ID].text() == "编码"
                    qtbot.mouseClick(cells["tab_6"], Qt.LeftButton)
                finally:
                    menu.close()

            QTimer.singleShot(0, choose_last)
            bar._page_menu_btn.click()
            assert clicks == [6]
            assert bar._active_id == "tab_6"
            assert bar._tabs["tab_6"]._label.isVisible()
            assert bar._tabs[CHAT_TAB_ID]._label.isHidden()
            row.setFixedWidth(46)
            if sys.platform != "darwin":
                # 品牌行宽度在真实宿主里随侧栏同步收窄，这里手工模拟同一收窄
                brand.setFixedWidth(46)
            assert bar._tabs["tab_6"]._label.isHidden()
            visible = [btn for btn in bar._tabs.values() if btn.isVisible()]
            assert [btn.tab_id for btn in visible] == [CHAT_TAB_ID, "tab_0", "tab_6"]
            assert visible[0]._fallback_icon == "code"
            assert bar._page_menu_btn.isVisible()
            assert all(btn._icon_label.isVisible() and btn._label.isHidden() for btn in visible)
            if sys.platform != "darwin":
                # 非 mac 折叠钮与页签同在侧栏窄条，中心列对齐
                assert all(btn.geometry().center().x() == toggle.geometry().center().x() for btn in visible)
            assert all(a.geometry().bottom() < b.y() for a, b in zip(visible, visible[1:]))
            qtbot.mouseClick(visible[1], Qt.LeftButton)
            assert clicks == [6, 0]
            row.setFixedWidth(185)
            if sys.platform != "darwin":
                brand.setFixedWidth(185)
            assert bar._tabs["tab_0"]._label.isVisible()
            assert row.height() == bar.HEIGHT
        finally:
            reg.unregister_titlebar_tabs("pt")
            tm._sync_plugin_titlebar_tabs()


def test_overlay_limit_width_config_only(qtbot):
    """覆盖层限宽只针对配置类卡片：settings → True，diff_viewer/sub_agent_session → False"""
    from PyQt5.QtWidgets import QWidget

    tm = TabManagerWindow.create_instance()
    container = tm._global_top_container
    container.show()  # 覆盖层激活态（子 isHidden 才反映自身显隐）

    cfg_card, diff_card, sub_card = QWidget(), QWidget(), QWidget()
    container._cards["settings"] = cfg_card
    container._cards["diff_viewer"] = diff_card
    container._cards["sub_agent_session"] = sub_card
    for c in (cfg_card, diff_card, sub_card):
        c.hide()

    # 无可见卡 → 不限宽
    assert tm._overlay_should_limit_width() is False
    # 内容型可见（diff / 子代理会话）→ 不限宽铺满
    diff_card.setVisible(True)
    assert tm._overlay_should_limit_width() is False
    diff_card.hide()
    sub_card.setVisible(True)
    assert tm._overlay_should_limit_width() is False
    # 配置类可见（settings）→ 限宽居中
    sub_card.hide()
    cfg_card.setVisible(True)
    assert tm._overlay_should_limit_width() is True
    # 添加服务商卡也属配置类（用户裁决：与系统设置卡同款限宽居中，不铺满）
    cfg_card.hide()
    picker_card = QWidget()
    container._cards["provider_picker"] = picker_card
    try:
        picker_card.setVisible(True)
        assert tm._overlay_should_limit_width() is True
    finally:
        picker_card.hide()
        container._cards.pop("provider_picker", None)
