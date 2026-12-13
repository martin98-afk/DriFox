# -*- coding: utf-8 -*-
"""回归测试：模型选择卡片打开性能与项目托盘让位

背景：
1. `_measure_name_width` 原实现每个服务商组新建 QLabel + setStyleSheet 重设字体。
   用户字体在本机不存在时（如 macOS 上的「楷体」），每次解析都重走 font family
   alias 填充；13 组 / 51 模型实测 `set_providers_data` 首次 145ms，其中 120ms
   全在该函数，用户感知为「点开模型选择卡要等」。
2. 卡片每次打开都全量重建（13 个标题 + 51 个 ModelItem，含能力解析与 QSS），
   数据没变也重建一遍。
3. 项目托盘挂在输入框上沿的 ComposerTray 里，不在 `_input_card` 内，系统卡片
   打开时只收起输入卡，托盘仍单独露出在卡片下方。

本测试验证：
- 测量探针与单名宽度跨组复用（不重复建 QLabel / 不重复测量同一模型名）
- 相同数据重复 set_providers_data 不重建 item，数据真变化时照常重建
- 系统卡片打开隐藏项目托盘、关闭按欢迎布局状态恢复
"""

import sys

import pytest
from PyQt5.QtWidgets import QApplication


@pytest.fixture(scope="module")
def _qapp():
    return QApplication.instance() or QApplication(sys.argv)


@pytest.fixture
def _no_caps(monkeypatch):
    """能力查询走空 dict，测试只关心测量与重建次数，不依赖 models.dev 数据"""
    import app.core.modelmeta.model_capabilities as mc

    monkeypatch.setattr(
        mc,
        "resolve_capabilities_for_model",
        lambda model, provider="": {},
    )


def _rows():
    return [
        ("甲", ["m-a", "m-b", "shared-model"], True),
        ("乙", ["m-c", "shared-model"], False),
    ]


class TestMeasureProbeReuse:
    def test_probe_and_width_cache_reused_across_groups(self, _qapp, _no_caps, monkeypatch):
        """13 组也不新建 13 个探针；同名模型第二次直接从缓存取"""
        import app.widgets.cards.settings.model_selector_card as msc

        probe_builds = {"n": 0}
        real_probe_for = msc._measure_probe_for

        def counting_probe_for(size=15):
            before = msc._measure_probe.get("key")
            result = real_probe_for(size)
            if msc._measure_probe.get("key") != before:
                probe_builds["n"] += 1
            return result

        monkeypatch.setattr(msc, "_measure_probe_for", counting_probe_for)
        msc._measure_probe.clear()

        first = msc._measure_name_width(["m-a", "m-b"])
        second = msc._measure_name_width(["m-c", "shared-model"])
        assert probe_builds["n"] == 1, "同一字体+字号只应构建一次探针"
        assert first > 12 and second > 12

        # 同名模型跨组：宽度缓存的命中不重新测量
        fm_calls = {"n": 0}
        fm, fm_bold, widths = real_probe_for(15)
        assert "m-a" in widths

        class _CountingFm:
            def __init__(self, inner):
                self._inner = inner

            def horizontalAdvance(self, text):
                fm_calls["n"] += 1
                return self._inner.horizontalAdvance(text)

        msc._measure_probe["fm"] = _CountingFm(fm)
        msc._measure_probe["fm_bold"] = _CountingFm(fm_bold)
        msc._measure_name_width(["m-a", "m-b"])
        assert fm_calls["n"] == 0, "已测量过的名字不应再次进入 horizontalAdvance"


class TestSetProvidersDataSkipRebuild:
    def test_same_data_does_not_rebuild(self, _qapp, _no_caps):
        from app.widgets.cards.settings.model_selector_card import ModelSelectorCardContent

        content = ModelSelectorCardContent()
        content.set_providers_data(_rows(), "甲", "m-a", {"甲": "甲", "乙": "乙"}, {"m-a": "说明"})
        first_items = list(content._model_widgets)
        assert len(first_items) == 5
        content.set_providers_data(_rows(), "甲", "m-a", {"甲": "甲", "乙": "乙"}, {"m-a": "说明"})
        assert content._model_widgets == first_items, "数据未变时不应重建 item"

    def test_data_change_rebuilds(self, _qapp, _no_caps):
        from app.widgets.cards.settings.model_selector_card import ModelSelectorCardContent

        content = ModelSelectorCardContent()
        content.set_providers_data(_rows(), "甲", "m-a", {"甲": "甲"}, {})
        first_items = list(content._model_widgets)
        # 当前模型变化 → 重建（选中态要跟着走）
        content.set_providers_data(_rows(), "甲", "m-b", {"甲": "甲"}, {})
        assert content._model_widgets != first_items
        assert content._active_model_item is not None
        assert content._active_model_item.model_name == "m-b"

    def test_search_filter_still_applies(self, _qapp, _no_caps):
        """搜索过滤只切显隐：可见项集合与匹配一致，且不重建 item"""
        from PyQt5.QtTest import QTest

        from app.widgets.cards.settings.model_selector_card import ModelSelectorCardContent

        content = ModelSelectorCardContent()
        content.set_providers_data(_rows(), "甲", "m-a", {"甲": "甲", "乙": "乙"}, {})
        first_items = list(content._model_widgets)
        content.set_search_filter("m-c")
        QTest.qWait(250)
        names = [w.model_name for w in content._model_widgets if not w.isHidden()]
        assert names == ["m-c"]
        assert content._model_widgets == first_items, "搜索不应重建 item"


class TestReopenScrollsToActiveModel:
    """回归：数据未变时跳过重建，但不能连「打开即定位到当前模型」一起跳过"""

    @staticmethod
    def _long_rows():
        return [
            ("甲", ["m-%02d" % i for i in range(30)], True),
            ("乙", ["n-%02d" % i for i in range(30)], False),
        ]

    def test_reopen_after_user_scroll_returns_to_active(self, _qapp, _no_caps):
        from PyQt5.QtTest import QTest

        from app.widgets.cards.settings.model_selector_card import ModelSelectorCardContent

        content = ModelSelectorCardContent()
        content.resize(600, 300)
        content.show()
        rows = self._long_rows()
        content.set_providers_data(rows, "甲", "m-25", {"甲": "甲", "乙": "乙"}, {})
        QTest.qWait(100)
        sb = content.scroll_area.verticalScrollBar()
        assert sb.maximum() > 0, "内容需足够长才能验证滚动"
        first = sb.value()
        assert first > 0, "首次打开就应滚到当前模型"

        # 用户手动滚到顶后关闭卡片
        sb.setValue(0)
        content.hide()
        _qapp.processEvents()

        # 重新打开：同一份数据（指纹命中、不重建）仍要回到当前模型
        content.show()
        _qapp.processEvents()
        content.set_providers_data(rows, "甲", "m-25", {"甲": "甲", "乙": "乙"}, {})
        QTest.qWait(100)
        assert sb.value() == first, "重新打开时数据未变也必须滚回当前模型"
        content.close()


class TestProjectTrayYieldsToSystemCard:
    """系统卡片打开让位：托盘随输入区一起隐藏，关闭按欢迎布局恢复"""

    @pytest.fixture
    def host(self, _qapp):
        from types import MethodType

        from PyQt5.QtWidgets import QWidget

        from app.main_widget import OpenAIChatToolWindow

        name = "_skeleton_placeholder"

        class _FakeWindow(QWidget):
            pass

        inst = _FakeWindow()
        # 托盘用真实 Qt widget 替身，断言 isVisible/isHidden
        tray = QWidget(inst)
        tray.show()
        inst._project_tray = tray
        inst._welcome_layout_active = True
        inst._system_cards_open = False
        inst.input_area = QWidget(inst)
        inst.input_area.show()
        inst._input_card = QWidget(inst)
        inst._apply_bottom_input_stack_style = lambda *a, **k: None
        inst._on_input_area_height_changed = lambda *a, **k: None
        inst._input_area_collapsed = False
        inst._input_card_uncollapsed_h = 91
        inst._start_input_collapse_anim = lambda *a, **k: None
        inst._window_id = "test-window"

        class _Mgr:
            def is_card_visible(self, cid, wid):
                return False

        inst._card_manager = _Mgr()
        inst._system_card_ids = set()
        for method in ("_on_system_card_opened", "_on_system_card_closed"):
            setattr(inst, method, MethodType(getattr(OpenAIChatToolWindow, method), inst))
        return inst

    def test_open_hides_tray(self, host):
        host._on_system_card_opened("model_selector")
        assert host._project_tray.isHidden(), "系统卡片打开时项目托盘必须让位"

    def test_close_restores_tray_in_welcome_layout(self, host):
        host._on_system_card_opened("model_selector")
        host._on_system_card_closed("model_selector")
        assert not host._project_tray.isHidden(), "欢迎布局下关闭卡片应恢复托盘"

    def test_close_keeps_tray_hidden_outside_welcome(self, host):
        host._welcome_layout_active = False
        host._on_system_card_opened("model_selector")
        host._on_system_card_closed("model_selector")
        assert host._project_tray.isHidden(), "非欢迎布局不应凭空露出托盘"
