"""手动对比 Qt 资源开销。运行 pytest -s tests/ui/_check_qt_team_usage.py。

固定场景为普通会话、增加四人团队、逐个访问、移除团队。仅统计主窗口对象树，
应用级服务和额外顶层窗口不计入。实际数量会随插件、平台和 Qt 版本变化。
"""

import gc

import pytest
from PyQt5.QtCore import QCoreApplication, QEvent, QObject, QTimer
from PyQt5.QtWidgets import QApplication, QWidget


def _snapshot(label, root):
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    QApplication.processEvents()
    gc.collect()
    timers = root.findChildren(QTimer)
    print(
        f"QT_USAGE {label} QWidget={len(root.findChildren(QWidget))}"
        f" QObject={len(root.findChildren(QObject))} QTimer={len(timers)}"
        f" active={sum(t.isActive() for t in timers)}"
    )


@pytest.mark.ui
@pytest.mark.perf
def test_measure_team(ui_app, qtbot):
    tm, origin = ui_app["tm"], ui_app["chat_window"]
    panel = tm._tab_panel
    original_size = tm.size()
    original_mode = panel.current_mode()
    sessions = []
    original = origin.session_manager.get_current_session()
    try:
        tm.resize(1200, 850)
        panel.set_mode("list", persist=False)
        qtbot.waitUntil(lambda: not origin._initialization_in_progress, timeout=25000)
        qtbot.wait(4200)  # 等待原版的延迟构建链和全局设置预热完成
        _snapshot("single", tm)
        for role in ("leader", "plan", "build", "review"):
            member = origin._create_team_member_session(role, team_label="文件树改造", run_id="measurement")
            assert member is not None
            sessions.append(member.session_id)
        qtbot.wait(4300)
        _snapshot("four", tm)
        for sid in sessions:
            assert tm._bind_session(sid) is origin
            qtbot.wait(700)
            assert origin._current_session_id == sid
        qtbot.wait(1800)
        _snapshot("visited", tm)
    finally:
        origin.backend.set_current_session(original)
        origin._display_current_session()
        for sid in sessions:
            origin._get_team_manager().leave_team(sid)
            origin.history_manager.delete_history_by_id(sid, missing_ok=True)
        origin._drop_session_workspace_states(sessions)
        tm.resize(original_size)
        panel.set_mode(original_mode, persist=False)
    qtbot.wait(1500)
    _snapshot("removed", tm)
    assert tm.get_current_window() is origin
    assert tm._windows == [origin] and not any(origin.backend.owns_session(sid) for sid in sessions)
