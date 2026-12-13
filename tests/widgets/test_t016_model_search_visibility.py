# -*- coding: utf-8 -*-
"""T-016 验收：模型选择卡搜索只切可见性，不重建。

覆盖：
1. ModelItem.__init__ 计数：首次 500，5 次不同查询后仍 500
2. set_providers_data 重建次数：搜索期间 0
3. _apply_search_filter 调用次数：5
4. 同词重复输入不增加 filter 次数（短路语义）
5. 可见项集合与匹配一致、每次过滤后滚动条 value==0、
   header 按组可见性正确、_update_sticky_header 跳过隐藏 header

运行：
    python -m pytest tests/widgets/test_t016_model_search_visibility.py -q -p no:cacheprovider
"""

import sys

import pytest
from PyQt5.QtWidgets import QApplication

PROVIDERS = 10
MODELS_PER_PROVIDER = 50
TOTAL_ITEMS = PROVIDERS * MODELS_PER_PROVIDER  # 500


@pytest.fixture(scope="module")
def _qapp():
    return QApplication.instance() or QApplication(sys.argv)


@pytest.fixture
def _no_caps(monkeypatch):
    """能力查询走空 dict，避免依赖 models.dev 数据与网络。"""
    import app.core.modelmeta.model_capabilities as mc

    monkeypatch.setattr(mc, "resolve_capabilities_for_model", lambda model, provider="": {})


def _rows():
    return [
        (f"p{i}", [f"m-{i}-{j:02d}" for j in range(MODELS_PER_PROVIDER)], i == 0)
        for i in range(PROVIDERS)
    ]


def _content():
    from app.widgets.cards.settings.model_selector_card import ModelSelectorCardContent

    content = ModelSelectorCardContent()
    content.set_providers_data(_rows(), "p0", "m-0-00", {}, {})
    return content


def _visible_names(content):
    return [w.model_name for w in content._model_widgets if not w.isHidden()]


def _expected_matches(query):
    return [
        f"m-{i}-{j:02d}"
        for i in range(PROVIDERS)
        for j in range(MODELS_PER_PROVIDER)
        if query in f"m-{i}-{j:02d}"
    ]


class TestNoRebuildOnSearch:
    def test_model_item_init_count_stable_across_five_queries(
        self, _qapp, _no_caps, monkeypatch
    ):
        """首次 500 次 ModelItem.__init__；5 次不同查询后仍 500。"""
        import app.widgets.cards.settings.model_selector_card as msc

        calls = {"n": 0}
        real_init = msc.ModelItem.__init__

        def counting_init(self, *args, **kwargs):
            calls["n"] += 1
            return real_init(self, *args, **kwargs)

        monkeypatch.setattr(msc.ModelItem, "__init__", counting_init)
        content = _content()
        assert calls["n"] == TOTAL_ITEMS, f"首次构建 {calls['n']} != {TOTAL_ITEMS}"

        for query in ("m-1", "m-2", "m-3", "m-4", "m-5"):
            content.set_search_filter(query)
            content._do_rebuild()
        assert calls["n"] == TOTAL_ITEMS, (
            f"5 次查询后 ModelItem.__init__ 增加到 {calls['n']}，搜索不应重建 item"
        )

    def test_set_providers_data_not_called_by_search(self, _qapp, _no_caps, monkeypatch):
        """搜索期间 set_providers_data 重建次数必须为 0。"""
        from app.widgets.cards.settings.model_selector_card import ModelSelectorCardContent

        content = _content()
        calls = {"n": 0}
        real_set = ModelSelectorCardContent.set_providers_data

        def counting_set(self, *args, **kwargs):
            calls["n"] += 1
            return real_set(self, *args, **kwargs)

        monkeypatch.setattr(ModelSelectorCardContent, "set_providers_data", counting_set)
        for query in ("m-1", "m-2", "m-3", "m-4", "m-5"):
            content.set_search_filter(query)
            content._do_rebuild()
        assert calls["n"] == 0, f"搜索触发了 {calls['n']} 次 set_providers_data 重建"

    def test_apply_search_filter_called_five_times(self, _qapp, _no_caps, monkeypatch):
        """5 次不同查询 = 5 次 _apply_search_filter。"""
        from app.widgets.cards.settings.model_selector_card import ModelSelectorCardContent

        content = _content()
        calls = {"n": 0}
        real_apply = ModelSelectorCardContent._apply_search_filter

        def counting_apply(self):
            calls["n"] += 1
            return real_apply(self)

        monkeypatch.setattr(ModelSelectorCardContent, "_apply_search_filter", counting_apply)
        for query in ("m-1", "m-2", "m-3", "m-4", "m-5"):
            content.set_search_filter(query)
            content._do_rebuild()
        assert calls["n"] == 5, f"_apply_search_filter 调用 {calls['n']} 次 != 5"

    def test_same_query_short_circuits(self, _qapp, _no_caps, monkeypatch):
        """同词重复输入不增加 filter 次数（_do_rebuild 短路）。"""
        from app.widgets.cards.settings.model_selector_card import ModelSelectorCardContent

        content = _content()
        calls = {"n": 0}
        real_apply = ModelSelectorCardContent._apply_search_filter

        def counting_apply(self):
            calls["n"] += 1
            return real_apply(self)

        monkeypatch.setattr(ModelSelectorCardContent, "_apply_search_filter", counting_apply)
        content.set_search_filter("m-1")
        content._do_rebuild()
        content.set_search_filter("m-1")
        content._do_rebuild()
        assert calls["n"] == 1, f"同词重复输入触发了 {calls['n']} 次过滤，应短路为 1"


class TestVisibilitySemantics:
    def test_visible_items_match_query(self, _qapp, _no_caps):
        """可见项集合与匹配集合一致，且不重建（总数仍 500）。"""
        content = _content()
        content.set_search_filter("m-1")
        content._do_rebuild()
        assert sorted(_visible_names(content)) == sorted(_expected_matches("m-1"))
        assert len(content._model_widgets) == TOTAL_ITEMS

    def test_empty_query_restores_all(self, _qapp, _no_caps):
        """清空查询后全部恢复可见。"""
        content = _content()
        content.set_search_filter("m-1")
        content._do_rebuild()
        content.set_search_filter("")
        content._do_rebuild()
        assert len(_visible_names(content)) == TOTAL_ITEMS

    def test_scrollbar_resets_after_each_filter(self, _qapp, _no_caps):
        """每次过滤后滚动条 value == 0。"""
        content = _content()
        content.resize(600, 300)
        content.show()
        _qapp.processEvents()
        sb = content.scroll_area.verticalScrollBar()
        sb.setValue(sb.maximum())
        content.set_search_filter("m-1")
        content._do_rebuild()
        assert sb.value() == 0
        sb.setValue(sb.maximum())
        content.set_search_filter("m-2")
        content._do_rebuild()
        assert sb.value() == 0
        content.close()

    def test_header_visibility_follows_group(self, _qapp, _no_caps):
        """只有存在可见项的服务商 header 才显示。"""
        content = _content()
        content.set_search_filter("m-3-")
        content._do_rebuild()
        for header_widget, provider_name in content._provider_headers:
            if provider_name == "p3":
                assert not header_widget.isHidden(), "p3 有匹配项，header 应可见"
            else:
                assert header_widget.isHidden(), f"{provider_name} 无匹配项，header 应隐藏"

    def test_no_result_label(self, _qapp, _no_caps):
        """无匹配时显示空态标签，恢复后隐藏。"""
        content = _content()
        content.set_search_filter("no-such-model")
        content._do_rebuild()
        assert content._no_result_label is not None
        assert not content._no_result_label.isHidden()
        assert "no-such-model" in content._no_result_label.text()
        content.set_search_filter("m-1")
        content._do_rebuild()
        assert content._no_result_label.isHidden()

    def test_stretch_added_once(self, _qapp, _no_caps):
        """多次过滤不得累积弹簧（layout 中 stretch 恒为 1）。"""
        content = _content()
        for query in ("m-1", "m-2", "m-3", "", "m-4"):
            content.set_search_filter(query)
            content._do_rebuild()
        stretches = 0
        for i in range(content.content_layout.count()):
            item = content.content_layout.itemAt(i)
            if item is not None and item.spacerItem() is not None:
                stretches += 1
        assert stretches == 1, f"layout 中有 {stretches} 个弹簧，应恒为 1"


class TestStickyHeaderSkipsHidden:
    def test_sticky_header_ignores_hidden_header(self, _qapp, _no_caps):
        """隐藏 header 的 y() 是陈旧值：吸顶必须跳过它。

        构造：header1 可见 y=0，header2 隐藏 y=100，滚动 150。
        正确实现跳过 header2 → 吸顶 p0；不跳过 → 吸顶 p1。
        """
        from PyQt5.QtWidgets import QWidget

        content = _content()
        emitted = []
        content.stickyProviderChanged.connect(emitted.append)

        h1 = QWidget(content.content_widget)
        h1.setGeometry(0, 0, 100, 20)
        h1.show()
        h2 = QWidget(content.content_widget)
        h2.setGeometry(0, 100, 100, 20)
        h2.hide()
        content._provider_headers = [(h1, "p0"), (h2, "p1")]
        content.scroll_area.verticalScrollBar().setValue(150)
        emitted.clear()
        content._update_sticky_header()
        assert emitted and emitted[-1] == "p0", (
            f"吸顶结果 {emitted!r}：隐藏 header 未被跳过"
        )
