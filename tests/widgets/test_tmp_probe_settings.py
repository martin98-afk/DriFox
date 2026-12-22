# -*- coding: utf-8 -*-
"""临时探针：设置页打开/切页/工作台展开耗时与宿主几何（跑完即删）。"""

import time

import pytest

pytest.importorskip("PyQt5")

from PyQt5.QtCore import QEvent, QObject
from PyQt5.QtWidgets import QApplication, QWidget

from app.widgets.cards.card_manager import CardManager, ContainerType, GLOBAL_WINDOW_ID
from app.widgets.cards.settings.llm_settings_card import LLMSettingsCard
from app.widgets.tab_manager_window import TabManagerWindow


class _PaintCounter(QObject):
    def __init__(self):
        super().__init__()
        self.count = 0

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Paint:
            self.count += 1
        return False


def _pump(qapp, ms=50):
    end = time.perf_counter() + ms / 1000.0
    while time.perf_counter() < end:
        qapp.processEvents()
        time.sleep(0.002)


def test_probe_settings_perf(qtbot, qapp):
    TabManagerWindow._instance = None
    CardManager.reset_instance()
    tm = TabManagerWindow.create_instance()
    tm.complete_construction()
    qtbot.addWidget(tm)
    tm.resize(1600, 1000)
    tm.show()
    _pump(qapp, 100)
    mgr = tm._card_manager
    card = LLMSettingsCard(tm)
    card.setVisible(False)
    mgr.register_card(GLOBAL_WINDOW_ID, ContainerType.TOP, "settings", card, system_card=True)
    tm._global_top_container.add_card("settings", card)
    card.closed.connect(lambda: mgr.hide_card("settings", GLOBAL_WINDOW_ID))

    counter = _PaintCounter()
    qapp.installEventFilter(counter)

    t0 = time.perf_counter()
    mgr.show_card("settings", GLOBAL_WINDOW_ID)
    t1 = time.perf_counter()
    _pump(qapp, 50)
    t2 = time.perf_counter()
    paints_open = counter.count
    print(f"\n[probe] open show_card={1000*(t1-t0):.1f}ms pump={1000*(t2-t1):.1f}ms paints={paints_open}")
    print(f"[probe] host geom={tm._settings_fullwindow_host.geometry()} win={tm.rect()} active={tm._settings_fullwindow_active}")
    print(f"[probe] splitter sizes={tm._splitter.sizes()}")

    # 切页耗时
    order = [k for k in card._nav_order if k in card._nav_buttons]
    print(f"[probe] nav order={order} current={card._current_tab}")
    for tab in order:
        counter.count = 0
        t0 = time.perf_counter()
        card._set_active_page(tab)
        t1 = time.perf_counter()
        _pump(qapp, 30)
        t2 = time.perf_counter()
        print(
            f"[probe] tab={tab:12s} sync={1000*(t1-t0):6.1f}ms pump={1000*(t2-t1):6.1f}ms paints={counter.count}"
        )

    # 工作台展开：宿主是否覆盖
    tm.set_workbench_visible(True, animate=False, persist=False, auto=False)
    _pump(qapp, 60)
    frame = tm._workbench_frame
    fx = frame.mapTo(tm, frame.rect().topLeft()).x()
    print(
        f"[probe] wb visible={tm.is_workbench_visible()} frame_x={fx} frame_w={frame.width()} "
        f"host={tm._settings_fullwindow_host.geometry()} win={tm.rect()}"
    )
    covered = tm._settings_fullwindow_host.geometry().right() >= fx
    print(f"[probe] settings host covers workbench: {covered}")

    # 带动画展开/收起耗时
    tm.set_workbench_visible(False, animate=False, persist=False, auto=False)
    _pump(qapp, 30)
    print(f"[probe] wb hidden host={tm._settings_fullwindow_host.geometry()}")
    counter.count = 0
    t0 = time.perf_counter()
    tm.set_workbench_visible(True, animate=True, persist=False, auto=False)
    _pump(qapp, 400)
    t1 = time.perf_counter()
    fx2 = frame.mapTo(tm, frame.rect().topLeft()).x()
    print(
        f"[probe] wb expand anim {1000*(t1-t0):.1f}ms paints={counter.count} "
        f"frame_x={fx2} frame_w={frame.width()} host={tm._settings_fullwindow_host.geometry()}"
    )
    counter.count = 0
    t0 = time.perf_counter()
    tm.set_workbench_visible(False, animate=True, persist=False, auto=False)
    _pump(qapp, 400)
    t1 = time.perf_counter()
    print(
        f"[probe] wb collapse anim {1000*(t1-t0):.1f}ms paints={counter.count} "
        f"host={tm._settings_fullwindow_host.geometry()} visible={tm.is_workbench_visible()}"
    )

    # 撑满：宿主是否让位到左栏宽
    tm.set_workbench_visible(True, animate=False, persist=False, auto=False)
    _pump(qapp, 60)
    tm.set_workbench_fullscreen(True)
    _pump(qapp, 60)
    fx3 = frame.mapTo(tm, frame.rect().topLeft()).x()
    print(
        f"[probe] wb fullscreen frame_x={fx3} frame_w={frame.width()} "
        f"host={tm._settings_fullwindow_host.geometry()}"
    )
    tm.set_workbench_fullscreen(False)
    _pump(qapp, 60)
    fx4 = frame.mapTo(tm, frame.rect().topLeft()).x()
    print(
        f"[probe] wb unfullscreen frame_x={fx4} frame_w={frame.width()} "
        f"host={tm._settings_fullwindow_host.geometry()}"
    )

    qapp.removeEventFilter(counter)
    mgr.hide_card("settings", GLOBAL_WINDOW_ID)
    _pump(qapp, 50)
    TabManagerWindow._instance = None
    CardManager.reset_instance()
