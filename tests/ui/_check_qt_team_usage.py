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
    windows = []
    try:
        tm.resize(1200, 850)
        panel.set_mode("list", persist=False)
        qtbot.waitUntil(lambda: not origin._initialization_in_progress, timeout=25000)
        qtbot.wait(4200)  # 等待原版的延迟构建链和全局设置预热完成
        _snapshot("single", tm)
        for role in ("leader", "plan", "build", "review"):
            win = origin._create_fresh_window(team_agent=role, team_name="文件树改造", team_run_id="measurement")
            assert win is not None
            windows.append(win)
        qtbot.waitUntil(lambda: all(not w._initialization_in_progress for w in windows), timeout=30000)
        qtbot.wait(4300)
        _snapshot("four", tm)
        for win in windows:
            panel.set_active_index(tm._windows.index(win))
            qtbot.wait(700)  # 覆盖隐藏页面 500ms 的回收窗口
            assert tm.get_current_window() is win
        qtbot.wait(1800)
        _snapshot("visited", tm)
    finally:
        panel.set_active_index(tm._windows.index(origin))
        for win in reversed(windows):
            tm.remove_window(win)
        tm.resize(original_size)
        panel.set_mode(original_mode, persist=False)
    qtbot.wait(1500)
    _snapshot("removed", tm)
    assert tm.get_current_window() is origin
    assert all(win not in tm._windows for win in windows)
