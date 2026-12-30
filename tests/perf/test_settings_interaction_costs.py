"""离屏测量设置卡片往返与共享帧换代，不把事件循环等待算进同步耗时。"""

import mmap
import sys
import time
from statistics import median

import pytest
from PyQt5.QtCore import QProcess
from PyQt5.QtWidgets import QLabel

from plugins.qt_frontend.qt import ExpandSettingCard
from plugins.qt_frontend.widgets.cards.settings.expand_height_mixin import DynamicHeightExpandCardMixin

pytestmark = pytest.mark.perf


def _measure(action):
    samples = []
    for _ in range(24):
        start = time.perf_counter_ns()
        action()
        samples.append((time.perf_counter_ns() - start) / 1e6)
    return median(samples[4:]), sorted(samples[4:])[-2]


def test_expand_many_settings(qtbot, qapp, monkeypatch):
    from plugins.qt_frontend.utils.design_tokens import Animations

    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)

    class Card(DynamicHeightExpandCardMixin, ExpandSettingCard):
        pass

    card = Card(None, "插件设置", "可用工具")
    qtbot.addWidget(card)
    card.resize(680, card.height())
    for i in range(120):
        card.viewLayout.addWidget(QLabel(f"工具 {i}"))
    card.show()
    qapp.processEvents()

    def cycle():
        for state in (True, False):
            card.setExpand(state)
            animation = card._expand_height_ani
            animation.setCurrentTime(animation.duration())

    print("120 行设置展开收起 P50/P95 ms", _measure(cycle))
    assert card.view.isHidden() and card.height() == card.card.height()


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS 共享帧")
def test_frame_map_churn(qtbot, monkeypatch):
    from plugins.qt_frontend.widgets import servo_view

    view = servo_view.ServoView()
    qtbot.addWidget(view)
    monkeypatch.setattr(view._process, "state", lambda: QProcess.Running)
    monkeypatch.setattr(view, "_send", lambda *args, **kwargs: None)

    def cycle():
        for kb in (15, 140, 4425, 0):
            view._resize_frame_mapping(kb * 1024)

    with monkeypatch.context() as legacy:
        legacy.setattr(servo_view, "_map_frame_file", lambda fd, size: mmap.mmap(fd, size, access=mmap.ACCESS_READ))
        print("Python 映射连续换代 P50/P95 ms", _measure(cycle))
    print("Qt 映射连续换代 P50/P95 ms", _measure(cycle))
    assert not view._frame_capacity and view._frame_mapping is None


def test_settings_nav_typing(qtbot, monkeypatch, tmp_path):
    from plugins.extension_host.contracts.plugin_config import parse_config_schema
    from plugins.extension_host.registries.plugin_config_registry import PluginConfigRegistry
    from plugins.qt_frontend.widgets.cards.settings.llm_settings_card import LLMSettingsCard
    from tests.widgets.test_plugin_settings_page import _FakePM, _info

    plugins = [_info(tmp_path, f"sample-{i}") for i in range(300)]
    manager = _FakePM(plugins, ())
    registry = PluginConfigRegistry()
    monkeypatch.setattr("plugins.extension_host.managers.plugin_manager.PluginManager.get_instance", lambda: manager)
    monkeypatch.setattr(PluginConfigRegistry, "get_instance", staticmethod(lambda: registry))
    for info in plugins:
        fields = [{"key": f"voice{i}", "label": f"语音播报选项{i}", "type": "text"} for i in range(20)]
        registry.register(parse_config_schema(info.name, {"fields": fields, "title": info.name}))

    card = LLMSettingsCard()
    qtbot.addWidget(card)

    def cycle():
        for word in ("语", "语音", "语音播", "语音播报"):
            card._nav_search.setText(word)
        assert len(card._nav_plugin_matches) == len(plugins)

    print("300 插件 6000 字段，设置搜索连续四键 P50/P95 ms", _measure(cycle))
    ready = set(card._page_ready)

    def with_results():
        cycle()
        card._flush_search()

    print("连续四键合并刷新结果 P50/P95 ms", _measure(with_results))
    view = card._search_results
    assert len(view.model().items) == 6000
    assert 0 < view.model().rowCount() < 100
    assert not view.findChildren(QLabel)
    assert card._page_ready == ready and card.pluginSettingsPage is None
    for _ in range(60):
        view.move_result(1)
    assert view.currentIndex().row() == 60
    assert view.model().rowCount() < 150
    assert view.model().canFetchMore(view.rootIndex())
