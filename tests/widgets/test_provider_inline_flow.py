# -*- coding: utf-8 -*-
"""供应商一页式配置（同一个 Web 页内：供应商列表 ↔ 供应商墙 ↔ 编辑/模型表）回归。"""

import json
from types import MethodType, SimpleNamespace

import pytest
from PyQt5.QtCore import QObject, pyqtSignal
from PyQt5.QtWidgets import QWidget


class _FakeSettingsWebPage(QWidget):
    """替身：记录 schema、JS 推送与动作，不启动 Servo。"""

    def __init__(self, schema, values_provider=None, writers=None, actions=None, parent=None):
        super().__init__(parent)
        self.schema = schema
        self.values_provider = values_provider
        self.writers = writers or {}
        self.actions = actions or {}
        self.events = []
        self.rebuilt = 0
        self._view = None
        self._loading = False
        self._suspended = False

    def call_js(self, fn, *args):
        self.events.append((fn, args))

    def set_schema(self, schema):
        self.schema = schema
        self.rebuilt += 1

    def push_value(self, key, value):
        self.events.append(("push_value", (key, value)))

    def refresh_style(self):
        pass


class _DummyBridge:
    def __init__(self):
        self.refreshed = 0

    def _refresh_items(self):
        self.refreshed += 1


def _provider_card(monkeypatch, provider_info=None):
    from plugins.model_backend.registries.provider_registry import ProviderDef, ProviderRegistry
    from plugins.qt_frontend.widgets.cards.settings import provider_edit_web_card as mod

    reg = ProviderRegistry()
    reg.register(
        ProviderDef(
            name="DeepSeek",
            api_url="https://api.deepseek.com",
            auth_type="bearer",
        ),
        source="plugin:test",
    )
    monkeypatch.setattr(ProviderRegistry, "_instance", reg)
    monkeypatch.setattr(ProviderRegistry, "get_instance", classmethod(lambda cls: reg))

    class _FakeSettings:
        def __init__(self):
            self.llm_model_overrides = SimpleNamespace(value={})
            self.llm_font_family = SimpleNamespace(value="")
            self.ui_font_family = SimpleNamespace(value="")
            self.saved = 0

        def set(self, item, value, save=False):
            item.value = value
            self.saved += 1

    fake_settings = _FakeSettings()
    from plugins.foundation.utils.config import Settings

    monkeypatch.setattr(Settings, "get_instance", classmethod(lambda cls: fake_settings))
    monkeypatch.setattr(mod, "SettingsWebPage", _FakeSettingsWebPage)

    info = provider_info or {
        "provider_name": "DeepSeek",
        "API_URL": "https://api.deepseek.com",
        "API_KEY": "sk-test",
        "认证方式": "bearer",
        "模型列表": ["deepseek-chat", "deepseek-reasoner"],
        "模型关闭列表": ["deepseek-reasoner"],
        "模型名称": "deepseek-chat",
        "模型刷新状态": "ok",
        "name": "DeepSeek 主配置",
    }
    card = mod.ProviderEditWebCard(
        provider_name="DeepSeek", provider_info=info, is_new=False, parent=None
    )
    return card, fake_settings


def _models_row(card):
    for section in card._section.schema.get("sections", []):
        for row in section.get("rows", []):
            if row.get("type") == "models":
                return row
    raise AssertionError("schema 缺少 models 行")


def test_custom_provider_is_independent_of_first_template(qtbot, monkeypatch):
    from plugins.qt_frontend.widgets.cards.settings import provider_edit_web_card as mod

    preset, _ = _provider_card(monkeypatch)
    qtbot.addWidget(preset)
    card = mod.ProviderEditWebCard(provider_name="", provider_info={}, is_new=True)
    qtbot.addWidget(card)
    custom = card._provider_type
    assert "自定义" in custom
    assert not card._form["api_url"] and not card._models
    assert card._auth_type() == "none"
    rows = {r["key"]: r for r in card._schema()["sections"][0]["rows"]}
    assert rows["pe:field:provider_type"]["options"][0]["value"] == custom
    assert not rows["pe:field:api_key"]["buttons"]
    card._write_value("pe:field:api_key", "sample")
    assert card._auth_type() == "bearer"
    generation = card._fetch_generation
    card._write_value("pe:field:provider_type", "DeepSeek")
    assert card._form["api_url"] == "https://api.deepseek.com"
    assert card._form["api_key"] == ""
    card._write_value("pe:field:api_key", "another-sample")
    card._write_value("pe:field:provider_type", custom)
    card._accept_fetch(generation, ["stale"], ["removed"], "")
    assert not card._models and not card._filtered_out_models
    assert not card._form["api_url"] and not card._form["api_key"]
    card._write_value("pe:field:api_url", "http://127.0.0.1:8000/v1")
    card._dispatch("pe:model:add:local-chat")
    with qtbot.waitSignal(card.saved) as saved:
        card._on_save()
    name, data = saved.args
    assert name == custom and data["认证方式"] == "none"
    assert data["模型名称"] == "local-chat" and data["API_KEY"] == ""


def test_fetch_button_tracks_current_connection(qtbot, monkeypatch):
    from plugins.qt_frontend.widgets.cards.settings import provider_edit_card

    card, _ = _provider_card(monkeypatch)
    qtbot.addWidget(card)
    calls = []

    def fetch(*args):
        calls.append(args)
        return ["example-model"]

    monkeypatch.setattr(provider_edit_card, "fetch_provider_models", fetch)
    card._write_value("pe:field:api_key", "sample")
    with qtbot.waitSignal(card.fetchSuccess):
        card._on_fetch_models()
        assert card._fetch_running
        card._on_fetch_models()
    assert len(calls) == 1
    assert not card._fetch_running
    events = [event for event in card._section.events if event[0] == "__setActionState"]
    assert [args[1] for _, args in events] == [True, False]
    card._on_fetch_success(["example-model"])
    assert ("__setStatus", ("pe:fetch_result", "获取到 1 个模型，列表中已有全部模型。")) in card._section.events
    card._set_fetch_running(True)
    card._write_value("pe:field:api_url", "http://127.0.0.1:8080")
    assert not card._fetch_running


def test_queued_login_cannot_fill_another_provider(qapp, qtbot, monkeypatch):
    from threading import Thread

    card, _ = _provider_card(monkeypatch)
    qtbot.addWidget(card)
    card._login_running = True
    generation = card._login_generation
    worker = Thread(target=card._do_login_thread, args=(lambda: {"api_key": "old-key"}, generation))
    worker.start()
    worker.join(2)
    assert not worker.is_alive()
    # 在主线程接收排队的回调之前，新的授权已开始。
    card._login_generation += 1
    card._form["api_key"] = ""
    qapp.processEvents()
    assert card._login_running and not card._form["api_key"]
    card._accept_login(generation, "", "旧请求失败")
    assert card._login_running


def test_provider_model_unified_list_schema_and_actions(qapp, monkeypatch):
    card, _fake = _provider_card(monkeypatch)
    row = _models_row(card)
    assert "available" not in row and "discovery" not in row
    assert row["add_action"] == "pe:model:add"
    assert [b["action"] for b in row["batch_actions"]] == [
        "pe:model:batch:enable",
        "pe:model:batch:disable",
        "pe:model:batch:delete",
    ]
    assert "candidates" in row
    items = {it["name"]: it for it in row["items"]}
    assert set(items) >= {"deepseek-chat", "deepseek-reasoner"}
    assert items["deepseek-chat"]["enabled"] is True
    assert items["deepseek-reasoner"]["enabled"] is False
    assert "adv" not in items["deepseek-chat"]
    assert items["deepseek-chat"]["caps_action"] == "pe:model:caps:deepseek-chat"
    assert "prices" in items["deepseek-chat"]

    # 行内开关写回模型关闭列表
    card._write_value("pe:model_on:deepseek-reasoner", "true")
    assert "deepseek-reasoner" not in card._disabled
    card._write_value("pe:model_on:deepseek-chat", "false")
    assert "deepseek-chat" in card._disabled

    card._section.events.clear()
    card._dispatch("pe:model:add:custom-a,custom-b")
    assert card._models[:2] == ["custom-b", "custom-a"], "新增模型置顶"
    assert any(fn == "__setModels" for fn, _a in card._section.events)

    card._dispatch("pe:model:batch:disable:" + json.dumps(["custom-a"]))
    assert "custom-a" in card._disabled
    card._dispatch("pe:model:batch:enable:" + json.dumps(["deepseek-chat"]))
    assert "deepseek-chat" not in card._disabled
    card._dispatch("pe:model:batch:delete:" + json.dumps(["custom-a"]))
    assert "custom-a" not in card._models and "custom-a" not in card._disabled

    card._dispatch("pe:model:delete:custom-b")
    assert "custom-b" not in card._models
    card._dispatch("pe:model:restore:custom-b")
    assert card._models[0] == "custom-b"

    # 保存带出模型关闭列表
    card._disabled.add("deepseek-reasoner")
    saved = []
    card.saved.connect(lambda name, info: saved.append((name, info)))
    card._on_save()
    assert saved and saved[0][1]["模型关闭列表"] == ["deepseek-reasoner"]
    card.dispose()


def test_settings_side_nav_background_transparent():
    from plugins.qt_frontend.widgets.cards.settings.llm_settings_card import LLMSettingsCard

    card = LLMSettingsCard.__new__(LLMSettingsCard)
    card.__dict__["_fullwindow_mode"] = True
    qss = LLMSettingsCard._nav_frame_style(card)
    assert "QFrame#settingsSideNav {" in qss
    assert "background: transparent;" in qss
    assert "TOOLBAR_BG" not in qss


def test_model_batch_actions_refresh_candidates_only_when_membership_changes(qtbot, monkeypatch):
    from plugins.qt_frontend.widgets.cards.settings import provider_edit_web_card as mod

    card, _ = _provider_card(monkeypatch)
    qtbot.addWidget(card)
    card._models = ["old", "old", "keep"]
    card._fetched_models = ["old", "keep", "restore"]
    card._filtered_out_models = ["restore", "filtered"]
    monkeypatch.setattr(mod, "constants", SimpleNamespace(get_merged_provider_models=lambda: {}))
    monkeypatch.setattr(card, "_caps_for", lambda name: {})
    card._dispatch('pe:model:batch:disable:["keep","missing"]')
    assert "keep" in card._disabled and "missing" not in card._disabled
    assert card._section.events[-1] == ("__setModelStates", (["keep"], False))
    card._dispatch('pe:model:batch:delete:["old","keep"]')
    assert card._models == ["old"]
    assert "keep" not in card._disabled
    assert [row["name"] for row in card._section.events[-1][1][1]] == ["keep", "restore", "filtered"]
    card._dispatch("pe:model:restore:restore")
    assert card._models == ["restore", "old"]
    assert [row["name"] for row in card._section.events[-1][1][1]] == ["keep", "filtered"]


def test_provider_edit_card_embedded_into_same_web_page(qapp, monkeypatch):
    """页内编辑表单复用统一 Web 页，不创建独立 SettingsWebPage / Qt 页。"""
    from plugins.foundation.utils.config import Settings
    from plugins.model_backend.registries.provider_registry import ProviderDef, ProviderRegistry
    from plugins.qt_frontend.widgets.cards.settings import provider_edit_web_card as mod

    reg = ProviderRegistry()
    reg.register(
        ProviderDef(name="DeepSeek", api_url="https://api.deepseek.com", auth_type="bearer"),
        source="plugin:test",
    )
    monkeypatch.setattr(ProviderRegistry, "_instance", reg)
    monkeypatch.setattr(ProviderRegistry, "get_instance", classmethod(lambda cls: reg))

    class _FakeSettings:
        llm_model_overrides = SimpleNamespace(value={})

        def set(self, *a, **k):
            pass

    monkeypatch.setattr(Settings, "get_instance", classmethod(lambda cls: _FakeSettings()))
    monkeypatch.setattr(
        mod,
        "SettingsWebPage",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("不应创建独立网页")),
    )

    page = _FakeSettingsWebPage({"sections": []})
    page._view = object()
    card = mod.ProviderEditWebCard(
        provider_name="",
        provider_info={"API_KEY": "sk"},
        is_new=True,
        preset_provider="DeepSeek",
        embedded_page=page,
    )
    card.activate_embedded()
    form_calls = [args for fn, args in page.events if fn == "__setProviderForm"]
    assert form_calls, "表单应推送到统一供应商 Web 页"
    payload = form_calls[0][0]
    assert payload["back_to"] == "wall"
    assert payload["back_label"] == "返回模板列表"
    assert payload["title"] == "添加: DeepSeek"
    assert any(row.get("type") == "models" for sec in payload["sections"] for row in sec.get("rows", []))

    page.events.clear()
    card.refresh_after_catalog_update()
    assert any(fn == "__setModels" for fn, _a in page.events)
    card.dispose()


def test_fetch_prunes_legacy_models_across_both_lists(qapp, monkeypatch):
    card, _fake = _provider_card(monkeypatch)
    card._models = ["gpt-4", "gpt-5", "team/gpt-4"]
    card._on_fetch_success(["gpt-4", "gpt-6", "gpt-6.1"])
    assert card._models == ["gpt-6.1", "gpt-6", "team/gpt-4"]
    assert "gpt-4" not in card._fetched_models
    card.dispose()


def test_fetch_success_merges_to_model_list(qapp, monkeypatch):
    import plugins.qt_frontend.qt as desktop_ui

    class _Bar:
        @staticmethod
        def success(*a, **k):
            pass

        error = info = warning = success

    monkeypatch.setattr(desktop_ui, "InfoBar", _Bar)
    card, _fake = _provider_card(monkeypatch)
    before = list(card._models)
    card._section.events.clear()
    card._on_fetch_success(["fresh-1", "fresh-2", "deepseek-chat"])
    assert card._models[:2] == ["fresh-2", "fresh-1"], "获取到的模型逐个置顶"
    assert set(before) <= set(card._models)
    assert card._fetched_models == ["fresh-1", "fresh-2", "deepseek-chat"]
    assert any(fn == "__setModels" for fn, _a in card._section.events)
    card.dispose()


# ── 统一供应商 Web 页（列表 / 供应商墙 / 表单）─────────────────────


class _FakeWeb:
    def __init__(self):
        self._view = object()
        self._loading = False
        self._suspended = False
        self.events = []
        self._form_payloads = []
        self.viewport_scroll = False

    def set_viewport_scroll(self, enabled):
        self.viewport_scroll = enabled

    def call_js(self, fn, *args):
        self.events.append((fn, args))
        if fn == "__setProviderForm":
            self._form_payloads.append(args[0])


def _bind_card_methods(obj):
    from plugins.qt_frontend.widgets.cards.settings.llm_settings_card import LLMSettingsCard

    for name in (
        "_call_provider_view",
        "_on_provider_web_loaded",
        "show_provider_wall",
        "show_provider_list",
        "open_provider_form",
        "close_provider_form",
        "end_provider_inline",
        "is_provider_inline_active",
        "_provider_write_value",
        "_provider_bridge",
        "_scroll_provider_page_to_top",
    ):
        setattr(obj, name, MethodType(getattr(LLMSettingsCard, name), obj))
    return obj


def _web_host():
    host = SimpleNamespace()
    host.__dict__.update(
        {
            "providerWebSection": _FakeWeb(),
            "_provider_inline_active": False,
            "_active_provider_form": None,
            "_provider_view_request": "list",
            "llmProviderCard": _DummyBridge(),
            "_page_widgets": {},
        }
    )
    host.provider_web_page = lambda: host.providerWebSection
    return _bind_card_methods(host)


class _FakeForm:
    def __init__(self):
        self.activated = 0
        self.disposed = 0
        self.writes = []

    def activate_embedded(self):
        self.activated += 1

    def _write_value(self, key, value):
        self.writes.append((key, value))

    def dispose(self):
        self.disposed += 1


def test_settings_card_web_views_switch_in_same_document(qapp):
    host = _web_host()
    form = _FakeForm()
    host.open_provider_form(form)
    assert form.activated == 1
    assert host.is_provider_inline_active() is True
    assert host.providerWebSection.viewport_scroll

    host.providerWebSection.events.clear()
    host.providerWebSection._form_payloads.clear()
    host._on_provider_web_loaded(True)
    assert form.activated == 2, "页面重载后应把当前表单重新推回同一文档"

    host._provider_write_value("pe:field:api_key", "sk-x")
    assert form.writes == [("pe:field:api_key", "sk-x")]

    host.show_provider_wall()
    assert form.disposed == 1
    assert not host.providerWebSection.viewport_scroll
    assert host._active_provider_form is None
    assert host._provider_view_request == "wall"
    assert ("__setProviderView", ("wall",)) in host.providerWebSection.events

    host.show_provider_list()
    assert host._provider_view_request == "list"
    assert ("__setProviderView", ("list",)) in host.providerWebSection.events

    host.open_provider_form(form)
    host.providerWebSection.events.clear()
    host.end_provider_inline(refresh=True)
    assert form.disposed == 2
    assert host.llmProviderCard.refreshed == 1
    assert ("__setProviderView", ("list",)) in host.providerWebSection.events


def test_settings_card_provider_schema_has_wall_and_catalog(qapp, monkeypatch):
    from plugins.model_backend.registries.provider_registry import ProviderDef, ProviderRegistry
    from plugins.qt_frontend.widgets.cards.settings.llm_settings_card import LLMSettingsCard

    reg = ProviderRegistry()
    reg.register(
        ProviderDef(name="DeepSeek", api_url="https://api.deepseek.com", auth_type="bearer"),
        source="plugin:test",
    )
    monkeypatch.setattr(ProviderRegistry, "_instance", reg)
    monkeypatch.setattr(ProviderRegistry, "get_instance", classmethod(lambda cls: reg))
    monkeypatch.setattr(LLMSettingsCard, "_provider_icon_uri", classmethod(lambda cls, name: ""))

    card = LLMSettingsCard.__new__(LLMSettingsCard)
    card.__dict__.update(
        llmProviderCard=SimpleNamespace(
            _providers=lambda: {
                "cfg-1": {
                    "provider_name": "DeepSeek",
                    "name": "DeepSeek",
                    "模型列表": ["deepseek-chat"],
                }
            },
            _default_provider=lambda: "cfg-1",
        )
    )
    schema = card._provider_schema()
    row = schema["sections"][0]["rows"][0]
    assert row["type"] == "providers"
    assert row["wall_groups"], "应带供应商墙分组数据"
    api_group = next(g for g in row["wall_groups"] if g["key"] == "API")
    assert any(it["name"] == "DeepSeek" and it["raw_name"] == "DeepSeek" for it in api_group["items"])
    custom = row["wall_groups"][-1]["items"][0]
    assert custom["custom"] is True and custom["raw_name"] == "__custom__"
    assert row["catalog"]["label"] == "模型缓存"
    assert row["catalog"]["busy"] is False


def test_model_catalog_payload_and_manual_refresh(qapp, monkeypatch):
    from plugins.model_backend.core.modelmeta import models_dev_sync as mds
    from plugins.qt_frontend.widgets.cards.settings.llm_settings_card import LLMSettingsCard

    class _Host(QObject):
        modelCatalogRefreshDone = pyqtSignal(object)

        def __init__(self, web):
            super().__init__()
            self.providerWebSection = web
            self._catalog_busy = False
            self._catalog_refresh_seq = 0
            self._active_provider_form = None
            self.llmProviderCard = None

        def provider_web_page(self):
            return self.providerWebSection

    web = _FakeWeb()
    host = _Host(web)
    host._format_catalog_time = getattr(LLMSettingsCard, "_format_catalog_time")
    for name in (
        "_model_catalog_payload",
        "refresh_model_catalog",
        "_on_catalog_worker_done",
        "_wait_catalog_refresh",
        "_on_model_catalog_refreshed",
        "_refresh_provider_catalog_ui",
        "_provider_bridge",
    ):
        setattr(host, name, MethodType(getattr(LLMSettingsCard, name), host))
    host.modelCatalogRefreshDone.connect(host._on_model_catalog_refreshed)

    fresh_result = mds.DynamicModelsResult(
        provider_models={"DeepSeek": ["deepseek-chat"]},
        model_capabilities={"deepseek-chat": {"context_limit": 128000}},
        fetched_at=1766400000.0,
        from_cache=False,
    )
    tick = {"n": 0}

    def _fake_get():
        tick["n"] += 1
        return fresh_result if tick["n"] > 1 else mds.DynamicModelsResult({}, {}, fetched_at=None)

    monkeypatch.setattr(mds, "get_dynamic_models", _fake_get)
    captured = {}

    def _fake_refresh(force=False, on_done=None):
        captured["force"] = force
        captured["on_done"] = on_done
        return True

    monkeypatch.setattr(mds, "refresh_dynamic_models_async", _fake_refresh)

    payload = host._model_catalog_payload()
    assert payload["label"] == "模型缓存"
    assert payload["dot"] == "off"

    host.refresh_model_catalog()
    assert captured["force"] is True
    busy_call = web.events[-1]
    assert busy_call[0] == "__setProviderCatalog"
    assert busy_call[1][0]["busy"] is True
    assert host._catalog_busy is True

    captured["on_done"](fresh_result)
    done_call = web.events[-1]
    assert done_call[0] == "__setProviderCatalog"
    assert done_call[1][0]["busy"] is False
    assert done_call[1][0]["dot"] == "ok"
    assert "1 个模型" in done_call[1][0]["meta"]
    assert host._catalog_busy is False


def test_provider_page_frontend_contracts():
    from plugins.qt_frontend.widgets.cards.settings.web_pages import models, providers

    pjs = providers.SCRIPT
    for token in (
        "pr-catalog",
        "provider:refresh_catalog",
        "provider:wall_pick:",
        "provider:add_custom",
        "provider:back_list",
        "provider:inline_back",
        "provider:inline_save",
        "provider-drag-handle",
        "provider:move:",
        "WebDragSort.attach",
        "window.__setProviderView",
        "window.__setProviderForm",
        "window.__setProviderCatalog",
        "window.__setProviderList",
        "PROVIDER_RENDERERS[row.key]",
    ):
        assert token in pjs, f"供应商页脚本缺少 {token}"

    mjs = models.SCRIPT
    mstyle = models.STYLE
    assert "makeSuggestCombo" in mjs
    assert ".pe-combo-btn" in mstyle and ".pe-combo-menu" in mstyle
    # 模型管理区下方是统一模型列表：工具条 + 批量操作 + 表头排序 + 行内开关
    for token in (
        ".models-toolbar",
        ".models-batch-bar",
        ".models-list",
        ".model-head",
        ".model-row",
        ".model-prices",
        ".models-candidates",
    ):
        assert token in mstyle
    for token in (
        "window.__setModels",
        "pe:model_on:",
        "pe:model:restore:",
        "batch_actions",
        "headCell(",
        "sortKey",
        "sortDesc",
    ):
        assert token in mjs
    # 整行可点即切换勾选（非互斥），Shift 范围勾选
    assert "selectModelRow" in mjs
    assert "setSelected(item, !selection.has(item))" in mjs
    assert "const multi = !!" not in mjs
    assert "rows) r.dataset.selected = 'false';" not in mjs
    assert "e.shiftKey" in mjs
    assert "anchorModel" in mjs
    assert "cursor: pointer;" in mstyle
    assert "__setModelWorkspace" not in mjs
    assert "max-height: 300px" not in mstyle
    assert "mw-panes" not in mjs and "mw-panes" not in mstyle


_MODEL_SELECTION_JS_HARNESS = r"""
function makeStub(tag) {
    const node = {
        tag: tag.toUpperCase(), cls: '', children: [], dataset: {}, style: {}, attrs: {},
        listeners: {}, _text: '', value: '', title: '', hidden: false, parent: null,
    };
    Object.defineProperty(node, 'childNodes', {
        get() { return node.children; },
    });
    Object.defineProperty(node, 'textContent', {
        get() { return node._text; },
        set(v) { node._text = String(v); node.children = []; },
    });
    Object.defineProperty(node, 'className', {
        get() { return node.cls; },
        set(v) { node.cls = v || ''; },
    });
    node.classList = {
        add(c) { if (!node.cls.split(' ').includes(c)) node.cls = (node.cls + ' ' + c).trim(); },
        contains(c) { return node.cls.split(' ').includes(c); },
        toggle(c, add) { if (add) this.add(c); else node.cls = node.cls.split(' ').filter(x => x !== c).join(' '); },
    };
    Object.defineProperty(node, 'innerHTML', { get: () => '', set: () => {} });
    Object.defineProperties(node, {
        parentNode: {get: () => node.parent},
        firstElementChild: {get: () => node.children[0] || null},
        nextSibling: {get: () => node.parent?.children[node.parent.children.indexOf(node) + 1] || null},
    });
    node.remove = () => {
        if (node.parent) node.parent.children.splice(node.parent.children.indexOf(node), 1);
        node.parent = null;
    };
    node.insertBefore = (c, ref) => {
        if (c === ref) return c;
        c.remove();
        const at = ref == null ? node.children.length : node.children.indexOf(ref);
        if (at < 0) throw new Error('unknown reference node');
        node.children.splice(at, 0, c);
        c.parent = node;
        return c;
    };
    node.appendChild = c => node.insertBefore(c, null);
    node.append = (...children) => children.forEach(child => node.appendChild(child));
    node.setAttribute = (k, v) => { node.attrs[k] = String(v); };
    node.getAttribute = k => (k in node.attrs ? node.attrs[k] : null);
    node.addEventListener = (ev, fn) => { (node.listeners[ev] || (node.listeners[ev] = [])).push(fn); };
    node.querySelectorAll = sel => {
        const parts = sel.trim().split(/\s+/);
        const matches = (c, part) => {
            const m = part.match(/^([^\[]*)(?:\[([^=\]]+)="([^"]*)"\])?$/);
            if (!m) return false;
            const cls = m[1];
            const clsOk = !cls ? true : cls.startsWith('.')
                ? c.cls.split(' ').includes(cls.slice(1))
                : c.tag === cls.toUpperCase();
            return clsOk && (!m[2] || c.dataset[m[2].slice(5)] === m[3]);
        };
        let cur = [node];
        for (const part of parts) {
            const next = [];
            for (const root of cur) {
                const visit = n => {
                    for (const c of n.children) {
                        if (matches(c, part)) next.push(c);
                        visit(c);
                    }
                };
                visit(root);
            }
            cur = next;
        }
        return cur;
    };
    node.querySelector = sel => node.querySelectorAll(sel)[0] || null;
    node.closest = sel => {
        const tags = sel.split(',').map(s => s.trim().toUpperCase());
        let cur = node;
        while (cur) {
            if (tags.includes(cur.tag) || (sel.startsWith('.') && cur.classList.contains(sel.slice(1)))) return cur;
            cur = cur.parent || null;
        }
        return null;
    };
    node.fire = (ev, extra = {}) => {
        const e = { target: node, preventDefault() {}, ...extra };
        for (const fn of node.listeners[ev] || []) fn(e);
    };
    return node;
}

global.window = global;
global.addEventListener = () => {};
global.ResizeObserver = class { observe() {} };
global.document = { createElement: makeStub, querySelector: () => null, addEventListener() {}, removeEventListener() {} };
global.SEARCH_ICON = '';
const bridge = { calls: [], invoke(a) { this.calls.push(a); }, setValue() {} };
function el(tag, cls, text) {
    const n = makeStub(tag);
    if (cls) n.className = cls;
    if (text != null) n.textContent = text;
    return n;
}
function makeSwitch(row) { const b = el('button', 'switch'); b.dataset.key = row.key; return b; }
function registerPage() {}
function fitAll() {}
function reportHeight() {}

__MODELS_SCRIPT__

const box = makeModels({
    key: 'pe_models',
    items: [
        { name: 'm1', enabled: true, prices: {} },
        { name: 'm2', enabled: true, prices: {} },
        { name: 'm3', enabled: true, prices: {} },
        { name: 'm4', enabled: true, prices: {} },
    ],
    batch_actions: [{ label: '启用所选', action: 'pe:model:batch:enable' }],
});
const rows = () => box.querySelectorAll('.model-row');
const selected = () => rows().filter(r => r.dataset.selected === 'true').map(r => r.dataset.model);
const cell = r => r.children.find(c => c.cls && c.cls.includes('model-text'));

// 普通连续点击多行：全部保持选中，再点一次取消该行
rows()[0].fire('click', { target: cell(rows()[0]) });
rows()[1].fire('click');
rows()[2].fire('click');
if (JSON.stringify(selected()) !== JSON.stringify(['m1', 'm2', 'm3'])) {
    throw new Error('plain clicks must accumulate: ' + JSON.stringify(selected()));
}
rows()[1].fire('click');
if (JSON.stringify(selected()) !== JSON.stringify(['m1', 'm3'])) {
    throw new Error('second click must toggle off only that row: ' + JSON.stringify(selected()));
}
// Shift 范围：追加勾上区间且不清已有选择
rows()[0].fire('click', { shiftKey: true });
if (JSON.stringify(selected()) !== JSON.stringify(['m1', 'm2', 'm3'])) {
    throw new Error('shift range must add range without dropping m3: ' + JSON.stringify(selected()));
}
// 批量栏按钮带全部选中项
box.querySelectorAll('.models-batch-bar button')
    .find(b => b.textContent === '启用所选').fire('click');
if (bridge.calls.length !== 1 || bridge.calls[0] !== 'pe:model:batch:enable:["m1","m2","m3"]') {
    throw new Error('batch invoke mismatch: ' + JSON.stringify(bridge.calls));
}
console.log(JSON.stringify({ ok: true, selected: selected() }));
"""


def test_provider_model_selection_is_not_mutually_exclusive(tmp_path):
    import shutil
    import subprocess

    node = shutil.which("node") or shutil.which("node.exe")
    if not node:
        pytest.skip("node 不可用")
    from plugins.qt_frontend.widgets.cards.settings.web_pages import models

    f = tmp_path / "model_selection_harness.js"
    f.write_text(
        _MODEL_SELECTION_JS_HARNESS.replace("__MODELS_SCRIPT__", models.SCRIPT),
        encoding="utf-8",
    )
    r = subprocess.run(
        [node, str(f)], capture_output=True, encoding="utf-8", errors="replace", timeout=30
    )
    assert r.returncode == 0, r.stderr[:1200]




def test_system_web_drag_sort_shared_by_start_page_and_models():
    from plugins.qt_frontend.widgets import web_drag_sort, workbench_start_page
    from plugins.qt_frontend.widgets.cards.settings.web_pages import build_document_parts, models

    assert "window.WebDragSort" in web_drag_sort.SCRIPT
    assert "wds-dragging" in web_drag_sort.STYLE
    assert "wds-placeholder" in web_drag_sort.STYLE
    # 拖拽柄必须是纯 CSS 点阵：Servo 重绘会丢掉内联 SVG，拖拽时其他柄会消失
    assert "wds-grip" in web_drag_sort.STYLE
    assert "gripHtml" in web_drag_sort.SCRIPT
    assert "gripSvg" not in web_drag_sort.SCRIPT
    assert "gripSvg" not in workbench_start_page._START_JS
    from plugins.qt_frontend.widgets.cards.settings.web_pages import providers as providers_mod

    assert "gripHtml" in providers_mod.SCRIPT
    assert "gripSvg" not in providers_mod.SCRIPT
    # 搜索图标定位由 base 的 .plugins-search 统一负责（margin-top 居中），页面不得再叠 transform
    assert ".pr-search svg" not in providers_mod.STYLE

    start_doc = workbench_start_page.build_document("", False)
    assert web_drag_sort.SCRIPT in start_doc
    assert web_drag_sort.STYLE in start_doc
    assert "window.WebDragSort.attach" in workbench_start_page._START_JS
    assert "reorderWithFlip" not in workbench_start_page._START_JS
    assert "ICON_GRIP" not in workbench_start_page._START_JS

    style, script = build_document_parts({"sections": [{"rows": [{"type": "providers"}]}]})
    assert web_drag_sort.STYLE in style and web_drag_sort.SCRIPT in script
    # 拖拽浮层必须不透明，避免下层文字透出重叠
    assert "var(--drag-bg" in web_drag_sort.STYLE
    assert "opacity: 1 !important" in web_drag_sort.STYLE

    from plugins.qt_frontend.widgets.cards.settings import context_pipeline_page as ctx_mod

    assert "WebDragSort.attach" in ctx_mod._SCRIPT
    assert "gripHtml" in ctx_mod._SCRIPT
    assert "gripSvg" not in ctx_mod._SCRIPT
    assert "handleSelector:'[data-grip]'" in ctx_mod._SCRIPT
    assert "action('reorder:'" in ctx_mod._SCRIPT
    assert "let drag=" not in ctx_mod._SCRIPT
    assert ".cpw-step.dragging" not in ctx_mod._STYLE


def test_provider_list_move_only_within_same_group(monkeypatch, qapp):
    from plugins.qt_frontend.qt import config as desktop_ui
    from PyQt5.QtCore import QObject

    from plugins.foundation.utils.config import Settings
    from plugins.qt_frontend.widgets.cards.settings.llm_settings_card import _ProviderListBridge

    providers = {
        "a": {"provider_name": "DeepSeek"},
        "oauth": {"provider_name": "OAuthOne"},
        "b": {"provider_name": "Moonshot"},
    }

    class ProviderItem(QObject):
        valueChanged = pyqtSignal(object)
        value = providers

    class _FakeCfg:
        llm_saved_providers = ProviderItem()

    monkeypatch.setattr(Settings, "get_instance", classmethod(lambda cls: _FakeCfg()))
    monkeypatch.setattr(
        _ProviderListBridge,
        "_provider_group_key",
        staticmethod(lambda cid, info: "OAuth" if info["provider_name"] == "OAuthOne" else "API"),
    )
    saved = []

    class _QConfig:
        @staticmethod
        def set(item, value, save=False):
            saved.append((item, list(value.keys()), save))

    monkeypatch.setattr(desktop_ui, "qconfig", _QConfig())

    bridge = _ProviderListBridge(QObject())
    refreshed = []
    bridge._refresh_items = lambda: refreshed.append(True)
    emitted = []
    bridge.providerChanged.connect(emitted.append)

    # 同类组内：b 拖到 a 前面
    bridge._move_provider_payload({"name": "b", "target": "a", "before": True, "group": "API"})
    assert saved == [(bridge.cfg.llm_saved_providers, ["b", "a", "oauth"], True)]
    assert refreshed == [True]
    assert list(emitted[-1].keys()) == ["b", "a", "oauth"]

    # 跨组拖拽被拒绝
    count = len(saved)
    bridge._move_provider_payload({"name": "oauth", "target": "a", "before": True})
    bridge._move_provider_payload({"name": "a", "target": "oauth", "before": False})
    assert len(saved) == count, "不同分组之间不允许拖拽排序"

    # 同组拖到后面
    bridge._move_provider_payload({"name": "b", "target": "a", "before": False})
    assert saved[-1][1] == ["a", "b", "oauth"]


# ── 控制器：列表 ↔ 供应商墙 ↔ 表单 与模型选择卡片跳转 ─────────────


class _FakeInlineCard(QObject):
    providerInlineLeaveRequested = pyqtSignal()
    providerInlineBackRequested = pyqtSignal()

    def __init__(self):
        super().__init__()
        self.web = _FakeWeb()
        self.llmProviderCard = _DummyBridge()
        self.view = "list"
        self.form = None
        self.wall_calls = 0
        self.list_calls = 0
        self.end_calls = []

    def provider_web_page(self):
        return self.web

    def show_provider_wall(self):
        self.wall_calls += 1
        self.view = "wall"
        self.form = None

    def show_provider_list(self):
        self.list_calls += 1
        self.view = "list"
        self.form = None

    def open_provider_form(self, form):
        self.form = form
        self.view = "form"

    def close_provider_form(self):
        self.form = None

    def end_provider_inline(self, *, refresh=False):
        self.end_calls.append(bool(refresh))
        self.view = "list"
        self.form = None


class _FakeEditForm(QObject):
    saved = pyqtSignal(str, dict)
    closed = pyqtSignal()

    def __init__(
        self,
        provider_name="",
        provider_info=None,
        is_new=True,
        parent=None,
        preset_provider="",
        embedded_page=None,
    ):
        super().__init__(parent)
        self.provider_name = provider_name
        self.provider_info = provider_info
        self.is_new = is_new
        self.parent_widget = parent
        self.preset_provider = preset_provider
        self.embedded_page = embedded_page
        self.disposed = 0
        self.activated = 0

    def activate_embedded(self):
        self.activated += 1

    def dispose(self):
        self.disposed += 1

    def _on_save(self):
        pass


def _controller(monkeypatch):
    from plugins.qt_frontend.widgets.cards import global_card_controller as cmod
    from plugins.qt_frontend.widgets.cards.settings import provider_edit_web_card as edit_mod

    monkeypatch.setattr(edit_mod, "ProviderEditWebCard", _FakeEditForm)
    ctl = cmod.GlobalCardController.__new__(cmod.GlobalCardController)
    card = _FakeInlineCard()
    ctl._settings_popup = card
    ctl._inline_provider_mode = ""
    ctl._inline_provider_is_new = False
    ctl._inline_provider_origin = ""
    return ctl, card


def test_controller_unified_provider_views_and_save(monkeypatch, qapp):
    ctl, card = _controller(monkeypatch)

    ctl._show_provider_add_inline()
    assert card.view == "wall"
    assert ctl._inline_provider_mode == "picker"

    ctl._inline_provider_wall_pick("DeepSeek")
    form = card.form
    assert isinstance(form, _FakeEditForm)
    assert form.embedded_page is card.web
    assert form.parent_widget is card
    assert form.is_new is True and form.preset_provider == "DeepSeek"
    assert card.view == "form"
    assert ctl._inline_provider_mode == "edit"
    assert ctl._inline_provider_origin == "wall"

    ctl._provider_inline_back()
    assert card.view == "wall"
    assert ctl._inline_provider_mode == "picker"
    assert ctl._inline_provider_origin == "wall"

    ctl._inline_provider_wall_pick("DeepSeek")
    form2 = card.form
    persisted = []
    refreshed = []
    monkeypatch.setattr(
        ctl,
        "_persist_provider_edit",
        lambda name, info, is_new: (persisted.append((name, is_new)) or True, "cfg-1"),
    )
    monkeypatch.setattr(ctl, "_refresh_after_provider_save", lambda name: refreshed.append(name))
    form2.saved.emit("DeepSeek", {"name": "x"})
    assert persisted == [("DeepSeek", True)]
    assert refreshed == ["DeepSeek"]
    assert card.end_calls[-1] is True
    assert card.view == "list"
    assert ctl._inline_provider_mode == ""

    ctl._show_provider_edit_inline(
        "cfg-9", {"name": "MyDS", "provider_name": "DeepSeek", "API_KEY": "k"}
    )
    form3 = card.form
    assert isinstance(form3, _FakeEditForm)
    assert form3.is_new is False
    assert form3.provider_info["config_id"] == "cfg-9"
    assert ctl._inline_provider_origin == "list"
    ctl._provider_inline_back()
    assert card.view == "list"
    assert ctl._inline_provider_mode == ""

    ctl._show_provider_add_inline()
    ctl._provider_inline_back()
    assert card.view == "list"
    assert ctl._inline_provider_mode == ""


def test_controller_open_provider_workspace_from_model_selector(monkeypatch, qapp):
    ctl, card = _controller(monkeypatch)
    opened = []
    ctl.open_settings = lambda tab=None: opened.append(tab)

    ctl.open_provider_workspace("wall")
    assert opened[-1] == "provider"
    assert card.view == "wall"

    ctl.open_provider_workspace(
        "edit", "cfg-9", {"name": "MyDS", "provider_name": "DeepSeek"}
    )
    assert card.view == "form"
    assert card.form.is_new is False
    assert card.form.provider_info["config_id"] == "cfg-9"

    ctl.open_provider_workspace("list")
    assert card.view == "list"


def test_model_selector_card_jumps_to_unified_provider_page(monkeypatch, qapp):
    from plugins.qt_frontend import main_widget as mw_mod

    calls = []

    class _CC:
        def open_provider_workspace(self, view, config_id="", provider_info=None):
            calls.append((view, config_id, provider_info))

    fake_cc = _CC()
    monkeypatch.setattr(
        "plugins.qt_frontend.widgets.cards.global_card_controller.get_global_card_controller",
        lambda: fake_cc,
    )

    class _Selector:
        def __init__(self):
            self.closed = 0

        def close(self):
            self.closed += 1

    win = SimpleNamespace(
        _model_selector_card=_Selector(),
        _model_selector_visible=lambda: True,
        _display_to_config_id={"DeepSeek": "cfg-1"},
        _valid_configs={"cfg-1": {"name": "DeepSeek", "provider_name": "DeepSeek"}},
        _current_provider_name="cfg-1",
    )

    mw_mod.OpenAIChatToolWindow._on_add_provider_from_card(win)
    assert calls[-1] == ("wall", "", None)
    assert win._model_selector_card.closed == 1

    mw_mod.OpenAIChatToolWindow._on_configure_providers_from_card(win, "DeepSeek")
    assert calls[-1] == ("edit", "cfg-1", win._valid_configs["cfg-1"])
    assert win._model_selector_card.closed == 2

    win._display_to_config_id = {}
    mw_mod.OpenAIChatToolWindow._on_configure_providers_from_card(win, "不存在的显示名")
    assert calls[-1][0] == "edit" and calls[-1][1] == "cfg-1", "映射失败时回退当前选中供应商"

    win._valid_configs = {}
    win._current_provider_name = ""
    mw_mod.OpenAIChatToolWindow._on_configure_providers_from_card(win, "nope")
    assert calls[-1] == ("list", "", None)


def test_provider_url_field_offers_preset_endpoint_combo(qapp, monkeypatch):
    """添加预置供应商：API URL 不再锁死，多端点走下拉切换，单端点仍是普通输入框。"""
    from plugins.model_backend.registries.provider_registry import ProviderDef, ProviderRegistry
    from plugins.foundation.utils.config import Settings
    from plugins.qt_frontend.widgets.cards.settings import provider_edit_web_card as mod

    reg = ProviderRegistry()
    reg.register(
        ProviderDef(
            name="多端供应商",
            api_url="https://a.example/v1",
            preset_urls=[
                "https://a.example/v1",
                "https://b.example/v1",
                "https://c.example/v1",
            ],
        ),
        source="plugin:test",
    )
    reg.register(
        ProviderDef(name="单端供应商", api_url="https://solo.example/v1"),
        source="plugin:test",
    )
    monkeypatch.setattr(ProviderRegistry, "_instance", reg)
    monkeypatch.setattr(ProviderRegistry, "get_instance", classmethod(lambda cls: reg))

    class _FakeSettings:
        llm_model_overrides = SimpleNamespace(value={})

        def set(self, *a, **k):
            pass

    monkeypatch.setattr(Settings, "get_instance", classmethod(lambda cls: _FakeSettings()))
    page = _FakeSettingsWebPage({"sections": []})
    page._view = object()

    def _url_row(preset):
        card = mod.ProviderEditWebCard(
            provider_name="",
            provider_info={},
            is_new=True,
            preset_provider=preset,
            embedded_page=page,
        )
        try:
            card.activate_embedded()
            payload = next(
                args[0] for fn, args in reversed(page.events) if fn == "__setProviderForm"
            )
        finally:
            card.dispose()
        return next(
            row
            for sec in payload["sections"]
            for row in sec["rows"]
            if row.get("key") == "pe:field:api_url"
        )

    multi = _url_row("多端供应商")
    assert multi["suggestions"] == [
        "https://a.example/v1",
        "https://b.example/v1",
        "https://c.example/v1",
    ]
    assert not multi.get("readonly"), "添加预置供应商时 URL 必须可切换，不能再 disabled"

    solo = _url_row("单端供应商")
    assert not solo.get("suggestions")
    assert not solo.get("readonly")


def test_login_status_and_save_wait_for_desktop_confirmation(qtbot, monkeypatch):
    from plugins.qt_frontend.qt.info_bar import InfoBar

    for kind in ("warning", "success", "error", "info"):
        monkeypatch.setattr(InfoBar, kind, lambda *a, **kw: None)
    card, _ = _provider_card(monkeypatch)
    qtbot.addWidget(card)
    saved = []
    card.saved.connect(lambda _, data: saved.append(data["API_KEY"]))
    card._login_running = True
    card._on_save()
    assert not saved
    card._accept_login(card._login_generation, "", "代理连接失败（503）")
    assert "503" in card._values()["pe:login_result"]
    assert card._form["api_key"] == "sk-test"
    card._login_running = True
    card._accept_login(card._login_generation, "fresh", "已授权")
    assert "保存" in card._values()["pe:login_result"]
    card._on_save()
    assert saved == ["fresh"]


def test_reauth_only_commits_interactive_login_on_explicit_save(qtbot, monkeypatch):
    from plugins.model_backend.registries.provider_registry import ProviderRegistry
    from plugins.qt_frontend.qt.info_bar import InfoBar

    monkeypatch.setattr(InfoBar, "success", lambda *a, **k: None)
    card, _ = _provider_card(monkeypatch)
    qtbot.addWidget(card)
    calls = []
    provider = ProviderRegistry.get_instance().get("DeepSeek")
    provider.capabilities["recover_login_hook"] = lambda old, new: calls.append((old, new)) or True
    saved = []
    card.saved.connect(lambda _, data: saved.append(data["API_KEY"]))
    card._login_running = True
    card._accept_login(card._login_generation, "fresh", "ok")
    assert calls == []
    card._on_save()
    assert calls == [("sk-test", "fresh")]
    assert saved == ["sk-test"]
    card._write_value("pe:field:api_key", "pasted")
    card._on_save()
    assert len(calls) == 1
    assert saved[-1] == "pasted"
