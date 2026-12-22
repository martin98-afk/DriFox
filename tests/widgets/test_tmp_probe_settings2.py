# -*- coding: utf-8 -*-
"""临时探针：设置页冷缓存切页/滚动/整窗进入耗时（跑完即删）。"""

import time

import pytest

pytest.importorskip("PyQt5")

from PyQt5.QtCore import QEvent, QObject
from PyQt5.QtWidgets import QWidget

from app.widgets.cards.card_manager import CardManager, ContainerType, GLOBAL_WINDOW_ID
from app.widgets.cards.settings import llm_settings_card as lsc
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


def test_probe_settings_cold(qtbot, qapp):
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
    slide = tm._content_stack.slide_in_progress()
    print(f"\n[probe] open sync={1000*(t1-t0):.1f}ms slide_in_progress={slide}")
    _pump(qapp, 400)
    print(f"[probe] after pump slide_in_progress={tm._content_stack.slide_in_progress()}")

    # 冷缓存切外观页
    lsc._THEME_PREVIEW_CACHE.clear()
    t0 = time.perf_counter()
    card._set_active_page("appearance")
    t1 = time.perf_counter()
    print(f"[probe] appearance cold sync={1000*(t1-t0):.1f}ms cache_n={len(lsc._THEME_PREVIEW_CACHE)}")
    _pump(qapp, 50)

    # 切回再切（热缓存）
    card._set_active_page("common")
    _pump(qapp, 30)
    t0 = time.perf_counter()
    card._set_active_page("appearance")
    t1 = time.perf_counter()
    print(f"[probe] appearance warm sync={1000*(t1-t0):.1f}ms")

    # 退出整窗（关闭）耗时
    counter.count = 0
    t0 = time.perf_counter()
    card._nav_back_btn.click()
    t1 = time.perf_counter()
    _pump(qapp, 100)
    print(f"[probe] close sync={1000*(t1-t0):.1f}ms paints={counter.count}")

    qapp.removeEventFilter(counter)
    _pump(qapp, 30)
    TabManagerWindow._instance = None
    CardManager.reset_instance()
