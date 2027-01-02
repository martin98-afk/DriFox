"""插件清单局部刷新时，当前表单、搜索词和键盘目标必须一致。"""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PyQt5 import sip

from plugins.extension_host.contracts.plugin_config import parse_config_schema
from plugins.extension_host.managers.plugin_config_store import PluginConfigStore
from plugins.extension_host.managers.plugin_manager import PluginManager
from plugins.extension_host.registries.plugin_config_registry import PluginConfigRegistry
from plugins.qt_frontend.widgets.cards.settings.plugin_settings_page import PluginSettingsPage
from plugins.qt_frontend.widgets.cards.settings.setting_search import SettingsIndex
from tests.widgets.test_plugin_settings_page import _FakePM, _info


@pytest.fixture
def settings(qtbot, monkeypatch, tmp_path):
    catalog = _FakePM([_info(tmp_path, name) for name in ("alpha", "beta", "charlie")], ())
    monkeypatch.setattr(PluginManager, "get_instance", staticmethod(lambda: catalog))
    monkeypatch.setattr("plugins.foundation.utils.app_paths.get_app_data_dir", lambda: tmp_path)
    registry = PluginConfigRegistry()
    monkeypatch.setattr(PluginConfigRegistry, "get_instance", staticmethod(lambda: registry))
    for info in catalog._plugins:
        fields = [{"key": key, "required": True} for key in ("first", "second")]
        schema = parse_config_schema(info.name, {"fields": fields})
        assert schema is not None
        registry.register(schema)
    page = PluginSettingsPage()
    qtbot.addWidget(page)
    page.resize(900, 600)
    page.reload()
    page.show()
    qtbot.waitUntil(lambda: not page._row_timer.isActive())
    return page, catalog


def test_manifest_display_and_search_reload_without_version_bump(settings):
    page, catalog = settings
    info = catalog._plugins[0]
    info.manifest["display_name"] = {"zh": "新标题"}
    info.manifest["keywords"] = ["检索词"]
    page.reload()
    assert page._rows[0]._name.text() == page._detail._title.text() == "新标题"
    assert page._entries[0].matches("检索词")
    info.manifest["keywords"][0] = "替换词"
    page.reload()
    assert page._entries[0].matches("替换词")
    assert not page._entries[0].matches("检索词")


def test_still_missing_but_changed_fields_refresh_hints(settings):
    page, _ = settings
    assert PluginConfigStore().set_values("alpha", {"first": "已填写"})
    page.reload()
    assert page._entries[0].missing == ["second"]
    assert page._detail._missing_hint.text() == "待填写：second"
    assert page._detail._form._rows["first"].text() == "已填写"


def test_unrelated_reload_retains_editor_and_reorders_only_changed_rows(settings, qtbot, tmp_path):
    page, catalog = settings
    editor = page._detail._form._rows["first"]
    editor.setText("进行中")
    first, middle, last = page._rows
    catalog._plugins.pop(1)
    catalog._plugins.append(_info(tmp_path, "bravo"))
    page.reload()
    qtbot.waitUntil(lambda: not page._row_timer.isActive())
    assert page._detail._form._rows["first"] is editor and editor.text() == "进行中"
    assert page._rows[0] is first and page._rows[1] is last
    assert [row._entry.info.name for row in page._rows] == ["alpha", "charlie", "bravo"]
    assert [page._list_layout.itemAt(i).widget() for i in range(len(page._rows))] == page._rows
    qtbot.waitUntil(lambda: sip.isdeleted(middle))
    qtbot.waitUntil(lambda: page._selection.indicator.isVisible())
    assert page._selection.indicator.geometry() == first.geometry()


def test_unloaded_plugin_releases_hidden_form(settings, qtbot):
    page, catalog = settings
    form = page._detail._form
    catalog._plugins.clear()
    page.reload()
    assert page._detail._entry is None and page._detail._form is None
    assert not page._rows and not page._entries
    qtbot.waitUntil(lambda: sip.isdeleted(form))


def test_plugin_link_does_not_open_intermediate_settings(settings, monkeypatch):
    page, _ = settings
    show = Mock(wraps=page._detail.show_entry)
    monkeypatch.setattr(page._detail, "show_entry", show)
    page._search.setText("beta")
    assert page.select_plugin("charlie")
    assert [call.args[0].info.name for call in show.call_args_list] == ["charlie"]
    assert page._detail._entry.info.name == page.selected_plugin() == "charlie"
    assert not page._search.text()


def test_search_skips_bad_keyword_metadata_without_losing_other_rows():
    info = SimpleNamespace(name="demo", manifest={"name": "测试", "keywords": ["音频"]})
    owner = SimpleNamespace(NAV_GROUPS=(), _nav_plugins=[info], _plugin_tab_infos={})
    card = SimpleNamespace(
        plugin_name="demo",
        title="播报",
        card_id="speech",
        metadata={
            "search_items": [
                {"key": "play", "path": ["试听"], "keywords": None},
                {"key": "speed", "path": ["播放速度"], "keywords": "语速"},
            ]
        },
    )
    index = SettingsIndex(owner, [card], [], lambda meta: meta["name"])
    for query, key in [("试听", "play"), ("音频 语速", "speed")]:
        words = query.split()
        names, groups = index.candidates(words)
        assert names == {"demo"}
        assert [item.key for item in index.results(words, groups)] == [key]


def test_search_matches_shared_group_without_leaking_to_neighbors():
    info = SimpleNamespace(name="sample", manifest={"name": "示例插件", "keywords": ["工具包"]})
    owner = SimpleNamespace(NAV_GROUPS=(), _nav_plugins=[info], _plugin_tab_infos={})
    fields = [
        {"key": "voice_A", "label": "音 量", "collapsed_group": "第一组"},
        {"key": "voice_B", "label": "音量", "collapsed_group": "第二组"},
        {"key": "nickname", "label": "语音", "collapsed_group": "第一组"},
        {"key": "internal", "label": "隐藏", "hidden": True},
    ]
    schema = parse_config_schema(info.name, {"fields": fields, "title": "配置面板"})
    index = SettingsIndex(owner, [], [schema], lambda meta: meta["name"])

    def find(query):
        words = query.casefold().split()
        _, groups = index.candidates(words)
        return [item.key for item in index.results(words, groups)]

    assert find("语音 第一组") == ["nickname"]
    assert find("音量") == ["voice_A", "voice_B"]
    assert find("示例插件 第二组 voice") == ["voice_B"]
    assert find("工具包 VOICE_A") == ["voice_A"]
    assert find("隐藏") == []


def test_same_version_replacement_shows_new_instance_data(settings, qtbot, tmp_path):
    page, catalog = settings
    store = PluginConfigStore()
    assert store.set_values("alpha", {"first": "旧值", "second": "已填写"})
    page.reload()
    assert page.select_plugin("alpha")
    old = page._detail._form
    old_generation = page._detail._entry.info.generation
    editor = old._rows["first"]
    assert editor.text() == "旧值"
    editor.setText("旧实例未保存的改动")
    catalog._plugins[0] = _info(tmp_path, "alpha")
    assert store.set_values("alpha", {"first": "新实例"})
    page.reload()
    editor.editingFinished.emit()
    assert store.get("alpha", "first") == "新实例"
    assert page._detail._entry.info.generation != old_generation
    assert page._detail._entry.info is not catalog._plugins[0]
    assert page._detail._form._rows["first"].text() == "新实例"
    qtbot.waitUntil(lambda: sip.isdeleted(old))


def test_refresh_during_batch_keeps_only_final_order(settings, qtbot, tmp_path):
    page, catalog = settings
    catalog._plugins.extend(_info(tmp_path, f"extra-{i}") for i in range(12))
    page.reload()
    page._append_rows()
    del catalog._plugins[3:9]
    page.reload()
    page._append_rows()
    assert PluginConfigStore().set_values("alpha", {"first": "新值", "second": "已填写"})
    page.reload()
    qtbot.waitUntil(lambda: not page._row_timer.isActive())
    assert len(page._rows) == len(page._entries)
    for i, entry in enumerate(page._entries):
        assert page._rows[i]._entry is entry and page._list_layout.itemAt(i).widget() is page._rows[i]
    assert page.selected_plugin() == "alpha"
    qtbot.waitUntil(lambda: page._selection.indicator.geometry() == page._active_geometry())


def test_theme_updates_generated_hints_without_rewalking_new_form(settings, monkeypatch):
    from plugins.qt_frontend.utils import design_tokens
    from plugins.qt_frontend.widgets.cards.settings import plugin_settings_page as settings_page

    page, _ = settings
    schema = parse_config_schema("alpha", {"fields": [{"key": "size", "description": "提示文本"}]})
    assert schema is not None
    PluginConfigRegistry.get_instance().register(schema)
    fonts = Mock(wraps=settings_page._apply_font)
    monkeypatch.setattr(settings_page, "_apply_font", fonts)
    page.reload()
    form = page._detail._form
    hint = form.findChild(settings_page.CaptionLabel, "configHint")
    assert hint is not None and hint.text() == "提示文本"
    assert all(call.args[0] is not form for call in fonts.call_args_list)
    monkeypatch.setattr(design_tokens, "get_ui_font_size", lambda: 21)
    monkeypatch.setattr(design_tokens, "scale_font_size", lambda size: size)
    monkeypatch.setattr(design_tokens.Colors, "TEXT_SECONDARY", "#178293")
    page.refresh_style()
    assert "#178293" in hint.styleSheet() and "font-size: 18px;" in hint.styleSheet()


def test_empty_search_roundtrip_restores_existing_detail(settings, qtbot):
    page, _ = settings
    form = page._detail._form
    page._search.setText("不存在的名称")
    page._apply_filter()
    assert page._detail.isHidden() and page._empty.isVisible()
    page._search.setText("alpha")
    page._apply_filter()
    assert page._detail.isVisible() and page._empty.isHidden()
    assert page._detail._form is form
    assert page.selected_plugin() == "alpha"
    qtbot.waitUntil(lambda: page._selection.indicator.isVisible())
    assert page._selection.indicator.geometry() == page._active_geometry()
