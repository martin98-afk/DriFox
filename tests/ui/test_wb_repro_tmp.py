from tests.ui.test_unified_session_flow import flow  # noqa: F401
from PyQt5.QtWidgets import QLabel

def test_repro_project_switch_then_send(flow, monkeypatch):
    mw, tm, qt = flow["mw"], flow["tm"], flow["qtbot"]
    from tests.ui.test_unified_session_flow import _seed_session
    _seed_session(mw, "hist-A", "hist-A", [{"role": "user", "content": "hi"}, {"role": "assistant", "content": "ok"}])
    flow["seeded"].add("hist-A")
    tm._bind_session("hist-A")
    qt.wait(50)
    print("=== 0 bind hist-A: wb._scope=", tm.workbench_panel._scope, "scope_key=", tm._wb_scope_key())

    # 用户切项目 -> _create_new_session(close_history=True) 后置为 no-op 检查
    # 模拟切项目路径：视图当前已经是空草稿，_create_new_session 直接创建新会话，
    # 且后续未被 enter_new_chat 的 _apply_active_window_switch 覆盖的情况
    mw._create_new_session(close_history=True, force_in_place=True)
    qt.wait(50)
    new_sid = mw.session_manager.get_current_session().session_id
    flow["history_sids"].add(new_sid)
    print("=== 1 new session", new_sid[:8], "wb._scope=", tm.workbench_panel._scope, "scope_key=", tm._wb_scope_key())

    # mock 一个可用的 page_id，放入 _plugin_infos 以便 panel.open_plugin_page 成功
    from types import SimpleNamespace
    wb = tm.workbench_panel
    pid = "music-studio"
    wb._create_plugin_widget = lambda info: QLabel(info.label)
    wb.apply_default_landing()
    wb._plugin_infos[pid] = SimpleNamespace(page_id=pid, label="播放器", widget_class=lambda: QLabel("music"), metadata={})
    print("wb._plugin_infos entries:", list(wb._plugin_infos)[:5])

    # 用户在右侧手动展开并打开 music-studio
    tm.set_workbench_visible(True, animate=False, auto=False)
    print("    before retry: pid in infos=", pid in wb._plugin_infos, "infos=", wb._plugin_infos)
    wb._plugin_infos[pid] = SimpleNamespace(page_id=pid, label="播放器", metadata={})
    ok = wb.open_plugin_page(pid, activate=True)
    qt.wait(50)
    print("=== 2 after opening music: ok=", ok, "wb._scope=", wb._scope, "is_vis=", tm.is_workbench_visible(), "cur_tab=", wb.current_tab_id(), "tab_order=", wb._tab_order, "scope_tabs=", wb._scope_tabs)
    print("    wb_visible_by_scope=", {k[:8]: v for k, v in tm._wb_visible_by_scope.items()}, "wb_tab_by_scope=", {k[:8]: v for k, v in tm._wb_tab_by_scope.items()})

    # 用户发送首条消息
    monkeypatch.setattr(mw, "_get_session_model_config", lambda sid: {"模型名称": "ui-test-model"})
    mw._on_send_clicked("hello from new chat")
    qt.wait(150)
    print("=== 3 after send: is_vis=", tm.is_workbench_defined() if hasattr(tm, 'is_workbench_defined') else tm.is_workbench_visible(), "cur_tab=", wb.current_tab_id(), "tab_order=", wb._tab_order, "wb._scope=", wb._scope)
