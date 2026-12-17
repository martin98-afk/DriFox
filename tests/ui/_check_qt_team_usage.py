import gc
from collections import Counter
import os
from pathlib import Path
import pytest
import psutil
from PyQt5.QtCore import QTimer, QObject, QEvent, QCoreApplication, Qt
from PyQt5.QtWidgets import QWidget, QApplication
from PyQt5.QtTest import QTest


@pytest.mark.ui
def test_measure(ui_app, qtbot):
    tm, origin = ui_app["tm"], ui_app["chat_window"]
    tm.resize(1200, 850)
    panel = tm._tab_panel
    panel.set_mode("list", persist=False)
    qtbot.waitUntil(lambda: not origin._initialization_in_progress, timeout=25000)
    qtbot.wait(3950)

    def record(label):
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        QApplication.processEvents()
        gc.collect()
        wins = tm._windows

        def stats(w):
            return (
                len(w.findChildren(QWidget)),
                len(w.findChildren(QObject)),
                len([x for x in w.findChildren(QTimer) if x.isActive()]),
                len(w.findChildren(QTimer)),
            )

        print(
            "MEASURE",
            label,
            stats(tm),
            [stats(w) for w in wins],
            len(QApplication.allWidgets()),
            round(psutil.Process().memory_info().rss / 1024**2, 1),
            flush=True,
        )
        for w in [wins[-1]]:
            print(
                "TREES",
                label,
                sorted(
                    [
                        (
                            len(child.findChildren(QWidget)),
                            type(child).__name__,
                            child.objectName(),
                            child.isVisible(),
                        )
                        for child in w.children()
                        if isinstance(child, QWidget)
                    ],
                    reverse=True,
                )[:16],
                flush=True,
            )
            print(
                "CARDS",
                label,
                sorted(
                    [
                        (len(child.findChildren(QWidget)), type(child).__name__)
                        for key, child in vars(w).items()
                        if isinstance(child, QWidget) and len(child.findChildren(QWidget)) >= 12
                    ],
                    reverse=True,
                )[:26],
                flush=True,
            )
            print(
                "TIMERS",
                label,
                [(type(x.parent()).__name__, x.interval()) for x in w.findChildren(QTimer) if x.isActive()],
                flush=True,
            )

    record("single")
    assert origin.homepage is not None
    windows = []
    for role in ["leader", "plan", "build", "review"]:
        w = origin._create_fresh_window(team_agent=role, team_name="文件树改造", team_run_id="measurement")
        assert w is not None
        windows.append(w)
    qtbot.waitUntil(lambda: all(not w._initialization_in_progress for w in windows), timeout=30000)
    qtbot.wait(3950)
    record("four")
    for i in range(1, 5):
        panel.set_active_index(i)
        qtbot.wait(120)
    qtbot.wait(350)
    record("visited")
    if getattr(tm, "_team_tray", None):
        tray = tm._team_tray
        for n, state in enumerate(["idle", "thinking", "streaming", "question"]):
            windows[n]._set_ai_state(state)
        tray.selected.emit(windows[0]._window_id)
        qtbot.wait(250)
        tm.grab().save(os.environ["DRIFOX_QT_SAVE"] + "/native.png")
        tray.fold.click()
        qtbot.wait(120)
        tm.grab().save(os.environ["DRIFOX_QT_SAVE"] + "/closed.png")
        tray.handle.click()
        qtbot.wait(100)
        from app.widgets.team_member_tray import _MemberMenu

        menu = tray.findChild(_MemberMenu)
        menu.grab().save(os.environ["DRIFOX_QT_SAVE"] + "/popup.png")
        menu.close()
        tray.fold.click()
        w = windows[0]
        w._pending_message_queue = [
            {"id": str(i), "text": text}
            for i, text in enumerate(
                [
                    "先梳理文件树组件的依赖关系",
                    "补充空目录和权限不足时的展示",
                    "在暗色主题下检查选中状态",
                    "记录大目录的首屏加载时间",
                    "整理本次改动的验收清单",
                ]
            )
        ]
        w._refresh_queue_card()
        undo = w._undo_delete_card
        undo.set_entry("已删除一轮消息", depth=2)
        undo.show_card()
        qtbot.wait(150)

        def shot(title):
            qtbot.wait(180)
            tm.grab().save(os.environ["DRIFOX_QT_SAVE"] + "/" + title + ".png")
            print(
                "HEADER",
                title,
                [
                    (type(o).__name__, o.isVisible(), o.geometry().getRect())
                    for o in (
                        w._composer_tray,
                        w._project_tray,
                        tray,
                        tray.strip,
                        w._composer_tray.queue_button,
                        w._queue_message_card,
                        undo,
                    )
                ],
                flush=True,
            )

        shot("combined")
        tray.fold.click()
        shot("membersplus")
        tm.resize(700, 750)
        shot("narrow")
        w._composer_tray.queue_button.click()
        shot("narrowq")
        tm.resize(1200, 850)
        w._set_welcome_layout(False)
        shot("convq")
        from app.utils import theme_mode

        mode = theme_mode.current_mode()
        theme_mode.set_mode("dark", save=False)
        qtbot.wait(450)
        shot("darkq")
        tray.fold.click()
        shot("darkm")
        theme_mode.set_mode(mode, save=False)
        undo.hide_card()
        w._pending_message_queue.clear()
        w._refresh_queue_card()
    panel.set_active_index(0)
    for win in reversed(windows):
        tm.remove_window(win)
    qtbot.wait(1500)
    record("removed")
