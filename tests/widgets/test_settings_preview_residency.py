"""验证预览缓存逐出、旧页面兼容和同源预览的单次传输。"""

import json
import sys
from types import SimpleNamespace

from PyQt5.QtQml import QJSEngine

from plugins.qt_frontend.widgets.cards.settings import llm_settings_card as settings
from plugins.qt_frontend.widgets.cards.settings.web_settings_page import SettingsWebPage


def test_shared_swatch_keeps_full_image_on_eviction(qapp, monkeypatch):
    page = SettingsWebPage.__new__(SettingsWebPage)
    values = ["one", '中"文', "three", "four"]
    opts = [{"value": value, "image": ""} for value in [*values, "other"]]
    page.__dict__["_schema"] = {"sections": [{"rows": [{"key": "theme_style", "options": opts}]}]}
    scripts = []
    page.__dict__["_run_js"] = scripts.append
    uri = "data:image/png;base64," + "AQID" * 128
    monkeypatch.setattr(settings, "_THEME_PREVIEW_CACHE", {})
    monkeypatch.setattr(settings, "_THEME_PREVIEW_BYTES", sys.getsizeof(uri) - 1)
    queue = settings._ThemePreviews.__new__(settings._ThemePreviews)
    queue.__dict__.update(_page=page, _pending={("image", 1): values}, _start_next=lambda: None)
    queue._receive(("image", 1), uri)
    assert not settings._THEME_PREVIEW_CACHE
    assert len(scripts) == 1 and scripts[0].count(uri) == 1
    assert [option["image"] for option in opts] == [uri] * len(values) + [""]
    engine = QJSEngine()
    engine.evaluate("var got = []; var window = {__setSwatchImage: function(k, v, u) { got.push([k, v, u]); }};")
    result = engine.evaluate(scripts[0])
    assert not result.isError(), result.toString()
    assert json.loads(engine.evaluate("JSON.stringify(got)").toString()) == [["theme_style", v, uri] for v in values]


def test_swatch_cache_updates_stamp_and_enforces_both_limits(monkeypatch):
    cache = {}
    monkeypatch.setattr(settings, "_THEME_PREVIEW_CACHE", cache)
    monkeypatch.setattr(settings, "_THEME_PREVIEW_LIMIT", 2)
    for path in ["one", "two", "one", "three"]:
        settings._remember_theme_preview(path, 1, "same")
    assert list(cache) == ["one", "three"]
    monkeypatch.setattr(settings, "_THEME_PREVIEW_BYTES", sys.getsizeof("new"))
    settings._remember_theme_preview("one", 2, "new")
    assert cache == {"one": (2, "new")}


def test_removed_providers_and_servers_cannot_fill_icon_cache():
    cache = {}
    for i in range(500):
        settings._remember_icon(cache, (str(i), bool(i % 2)), "image")
    assert len(cache) == 128 and ("499", True) in cache and ("0", False) not in cache
    settings._remember_icon(cache, ("large", False), "x" * 70000)
    assert ("large", False) not in cache


def test_legacy_page_receives_every_swatch(monkeypatch):
    received = []
    pending = {("shared", 1): ["left", "right"]}
    monkeypatch.setattr(settings, "_THEME_PREVIEW_CACHE", {})
    page = SimpleNamespace(set_swatch_image=lambda *args: received.append(args))
    queue = settings._ThemePreviews.__new__(settings._ThemePreviews)
    queue.__dict__.update(_page=page, _pending=pending, _start_next=lambda: None)
    queue._receive(("shared", 1), "image")
    assert received == [("theme_style", "left", "image"), ("theme_style", "right", "image")]
