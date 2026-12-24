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
    from app.plugins.registries.provider_registry import ProviderDef, ProviderRegistry
    from app.widgets.cards.settings import provider_edit_web_card as mod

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
            self.saved = 0

        def set(self, item, value, save=False):
            item.value = value
            self.saved += 1

    fake_settings = _FakeSettings()
    from app.utils.config import Settings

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


def test_provider_model_workspace_schema_and_binding(qapp, monkeypatch):
    card, _fake = _provider_card(monkeypatch)
    row = _models_row(card)
    assert "available" in row and "discovery" in row
    assert {it["name"] for it in row["items"]} >= {"deepseek-chat", "deepseek-reasoner"}
    item = next(it for it in row["items"] if it["name"] == "deepseek-chat")
    assert "adv" in item and "auto" in item["adv"]
    assert "enabled" not in item, "模型列表右侧不再有启停开关"
    assert item["adv"]["context"] == item["adv"]["auto"]["context_raw"]
    assert item["adv"]["context"] != ""
    assert item["adv"]["context_pinned"] is False

    card._section.events.clear()
    card._dispatch("pe:model:bind:" + json.dumps("new-model", ensure_ascii=False))
    assert card._models[-1] == "new-model"
    assert any(fn == "__setModelWorkspace" for fn, _a in card._section.events)

    card._dispatch("pe:model:bind:" + json.dumps("new-model", ensure_ascii=False))
    assert "new-model" not in card._models

    card._dispatch("pe:model:add:custom-a,custom-b")
    assert card._models[-2:] == ["custom-a", "custom-b"]

    card._dispatch(
        "pe:model:move:" + json.dumps({"name": "custom-b", "target": "custom-a", "before": True})
    )
    assert card._models[-2:] == ["custom-b", "custom-a"]
    card._dispatch("pe:model:move:" + json.dumps({"name": "custom-b", "delta": 1}))
    assert card._models[-2:] == ["custom-a", "custom-b"]

    card._dispatch("pe:model:batchbind:" + json.dumps({"names": ["deepseek-chat"], "bind": False}))
    assert "deepseek-chat" not in card._models
    card.dispose()


def test_custom_bound_models_mirrored_in_available_list(qapp, monkeypatch):
    """已绑定的自定义模型必须出现在左栏并保持勾选，不能左栏全空、右栏却有内容。"""
    info = {
        "provider_name": "DeepSeek",
        "API_URL": "https://api.deepseek.com",
        "API_KEY": "sk-test",
        "认证方式": "bearer",
        "模型列表": ["deepseek-chat", "jev-1.14", "gemini-decision-1"],
        "模型名称": "deepseek-chat",
        "name": "DeepSeek 主配置",
    }
    card, _fake = _provider_card(monkeypatch, info)
    row = _models_row(card)
    avail = row["available"]
    names = [it["name"] for it in avail]
    assert names[:2] == ["jev-1.14", "gemini-decision-1"], "自定义已绑定模型应置顶展示"
    assert next(it for it in avail if it["name"] == "jev-1.14").get("custom") is True
    assert next(it for it in avail if it["name"] == "deepseek-chat").get("custom") is None
    assert "jev-1.14" in [it["name"] for it in row["items"]]
    card.dispose()


def test_settings_side_nav_background_transparent():
    from app.widgets.cards.settings.llm_settings_card import LLMSettingsCard

    card = LLMSettingsCard.__new__(LLMSettingsCard)
    card.__dict__["_fullwindow_mode"] = True
    qss = LLMSettingsCard._nav_frame_style(card)
    assert "QFrame#settingsSideNav {" in qss
    assert "background: transparent;" in qss
    assert "TOOLBAR_BG" not in qss


def test_provider_model_advanced_defaults_and_pinned_override(qapp, monkeypatch):
    card, fake_settings = _provider_card(monkeypatch)
    auto_ctx = card._caps_for("deepseek-chat").get("context_limit")
    adv = card._model_advanced("deepseek-chat")
    assert adv["context"] == auto_ctx
    assert adv["context_pinned"] is False
    assert adv["max_output"] == card._caps_for("deepseek-chat").get("max_output_tokens")
    assert adv["max_output_pinned"] is False

    key = "DeepSeek||deepseek-chat"
    fake_settings.llm_model_overrides.value = {
        key: {"声明_上下文长度": 200000, "声明_最大输出": 65536}
    }
    adv2 = card._model_advanced("deepseek-chat")
    assert adv2["context"] == 200000 and adv2["context_pinned"] is True
    assert adv2["max_output"] == 65536 and adv2["max_output_pinned"] is True
    card.dispose()


def test_provider_model_inline_advanced_writes_overrides(qapp, monkeypatch):
    card, fake_settings = _provider_card(monkeypatch)
    card._section.events.clear()
    payload = {
        "name": "deepseek-chat",
        "context": "200000",
        "max_output": 65536,
        "vision": True,
        "thinking": False,
        "thinking_param": "reasoning_effort",
        "effort": "low/medium",
        "protocol": "transport:openai_responses",
    }
    card._apply_model_advanced(payload)
    assert fake_settings.saved == 1
    entry = fake_settings.llm_model_overrides.value["DeepSeek||deepseek-chat"]
    assert entry["声明_上下文长度"] == 200000
    assert entry["声明_最大输出"] == 65536
    assert entry["声明_支持图像"] is True
    assert entry["声明_支持思考"] is False
    assert entry["声明_思考参数"] == "reasoning_effort"
    assert entry["声明_思考强度"] == ["low", "medium"]
    assert entry["协议入口"] == "transport:openai_responses"
    assert any(fn == "__setModelMeta" for fn, _a in card._section.events)

    card._apply_model_advanced(
        {"name": "deepseek-chat", "context": None, "max_output": "", "vision": None,
         "thinking": None, "thinking_param": "", "effort": "", "protocol": ""}
    )
    entry2 = fake_settings.llm_model_overrides.value.get("DeepSeek||deepseek-chat", {})
    assert "声明_上下文长度" not in entry2
    assert "协议入口" not in entry2
    card.dispose()


def test_provider_model_inline_advanced_default_effort_roundtrip(qapp, monkeypatch):
    import app.core.modelmeta.model_capabilities as mc

    caps = {
        "context_limit": 200000,
        "supports_thinking": True,
        "thinking_param": "reasoning_effort",
        "reasoning_effort_values": ["low", "medium", "high", "xhigh"],
    }
    monkeypatch.setattr(mc, "get_model_capabilities", lambda model, provider="": dict(caps))
    card, fake_settings = _provider_card(monkeypatch)
    adv = card._model_advanced("deepseek-chat")
    assert adv["effort"] == ""
    assert adv["effort_pinned"] is False
    assert adv["default_effort"] == ""
    assert adv["auto"]["effort_values"] == ["low", "medium", "high", "xhigh"]
    assert adv["auto"]["default_effort"] == "low"
    assert adv["auto"]["default_effort_fixed"] is False

    card._apply_model_advanced({"name": "deepseek-chat", "default_effort": "high"})
    entry = fake_settings.llm_model_overrides.value["DeepSeek||deepseek-chat"]
    assert entry["思考等级"] == "high"
    assert card._model_advanced("deepseek-chat")["default_effort"] == "high"

    # 未传 default_effort 的旧载荷不得误清已保存的思考等级
    card._apply_model_advanced({"name": "deepseek-chat", "effort": "low/high"})
    entry2 = fake_settings.llm_model_overrides.value["DeepSeek||deepseek-chat"]
    assert entry2["思考等级"] == "high"
    assert entry2["声明_思考强度"] == ["low", "high"]

    # 选回「自动」：删除覆盖，回退模型默认
    card._apply_model_advanced({"name": "deepseek-chat", "default_effort": ""})
    entry3 = fake_settings.llm_model_overrides.value.get("DeepSeek||deepseek-chat", {})
    assert "思考等级" not in entry3

    # provider 默认参数已固定思考等级时，自动提示取固定值
    card._template = {"思考等级": "high"}
    adv_fixed = card._model_advanced("deepseek-chat")
    assert adv_fixed["auto"]["default_effort_fixed"] is True
    assert adv_fixed["auto"]["default_effort"] == "high"
    card.dispose()


def test_provider_edit_card_embedded_into_same_web_page(qapp, monkeypatch):
    """页内编辑表单复用统一 Web 页，不创建独立 SettingsWebPage / Qt 页。"""
    from app.utils.config import Settings
    from app.plugins.registries.provider_registry import ProviderDef, ProviderRegistry
    from app.widgets.cards.settings import provider_edit_web_card as mod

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
    assert payload["back_label"] == "返回供应商墙"
    assert payload["title"] == "添加: DeepSeek"
    assert any(row.get("type") == "models" for sec in payload["sections"] for row in sec.get("rows", []))

    page.events.clear()
    card.refresh_after_catalog_update()
    assert any(fn == "__setModelWorkspace" for fn, _a in page.events)
    card.dispose()


def test_save_flushes_inline_advanced_edits_before_persisting(qapp, monkeypatch):
    card, _fake = _provider_card(monkeypatch)
    card._section._view = object()
    card._section.events.clear()
    saved = []
    card.saved.connect(lambda name, info: saved.append((name, info)))

    card._on_save()
    assert saved == [], "存在 DOM 页时必须先等高级参数冲刷回执"
    flush_calls = [args for fn, args in card._section.events if fn == "__flushModelAdv"]
    assert len(flush_calls) == 1
    token = str(flush_calls[0][0])
    card._on_save()
    assert len([1 for fn, _a in card._section.events if fn == "__flushModelAdv"]) == 1

    card._dispatch("pe:model:adv_flushed:" + token)
    assert len(saved) == 1 and saved[0][0] == "DeepSeek"
    assert saved[0][1]["模型关闭列表"] == [], "取消开关后保存应清空旧关闭列表"
    card.dispose()


def test_fetch_result_populates_available_not_chosen(qapp, monkeypatch):
    card, _fake = _provider_card(monkeypatch)
    before = list(card._models)
    card._fetch_seq = 5
    card._section.events.clear()
    card._on_fetch_finished(5, True, (["fresh-1", "fresh-2"], ["legacy-x"], "ok", ""))
    assert card._models == before
    avail = card._available_models()
    i = avail.index("fresh-1")
    assert avail[i : i + 2] == ["fresh-1", "fresh-2"]
    assert "legacy-x" in avail
    assert card._discovery_status == "ready"
    assert any(fn == "__setModelWorkspace" for fn, _a in card._section.events)
    card._section.events.clear()
    card._on_fetch_finished(4, True, (["stale"], [], "ok", ""))
    assert "stale" not in card._available_models()
    assert card._section.events == []
    card.dispose()


def test_auto_fetch_on_show_fills_available_without_binding(qapp, monkeypatch, qtbot):
    fake_calls = []

    def _fake_fetch(api_url, api_key, provider_name, auth_type="bearer", capability_type="chat"):
        fake_calls.append((api_url, api_key, provider_name, auth_type, capability_type))
        return ["auto-one", "auto-two"], [], "ok"

    monkeypatch.setattr(
        "app.widgets.cards.settings.provider_edit_card.fetch_provider_models", _fake_fetch
    )
    card, _fake = _provider_card(monkeypatch)
    before = list(card._models)
    qtbot.addWidget(card)
    card.show()
    qtbot.waitUntil(lambda: card._discovery_status == "ready", timeout=3000)
    assert fake_calls and fake_calls[0][2] == "DeepSeek"
    assert "auto-one" in card._available_models()
    assert "auto-two" in card._available_models()
    assert card._models == before, "自动探测只更新服务模型，不自动绑定"
    card._last_auto_fetch_sig = card._auto_fetch_sig()
    qtbot.wait(250)
    assert len(fake_calls) == 1
    card.dispose()


def test_fetch_failure_marks_discovery_error_without_clearing_available(qapp, monkeypatch):
    card, _fake = _provider_card(monkeypatch)
    card._fetch_seq = 3
    card._on_fetch_finished(3, True, ([], [], "auth_failed", "鉴权失败（401/403）"))
    assert card._discovery_status == "error"
    assert "鉴权失败" in card._discovery_error
    disc = card._discovery_payload()
    assert disc["status"] == "error"
    assert "鉴权失败" in disc["text"]
    card.dispose()


# ── 统一供应商 Web 页（列表 / 供应商墙 / 表单）─────────────────────


class _FakeWeb:
    def __init__(self):
        self._view = object()
        self._loading = False
        self._suspended = False
        self.events = []
        self._form_payloads = []

    def call_js(self, fn, *args):
        self.events.append((fn, args))
        if fn == "__setProviderForm":
            self._form_payloads.append(args[0])


def _bind_card_methods(obj):
    from app.widgets.cards.settings.llm_settings_card import LLMSettingsCard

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

    host.providerWebSection.events.clear()
    host.providerWebSection._form_payloads.clear()
    host._on_provider_web_loaded(True)
    assert form.activated == 2, "页面重载后应把当前表单重新推回同一文档"

    host._provider_write_value("pe:field:api_key", "sk-x")
    assert form.writes == [("pe:field:api_key", "sk-x")]

    host.show_provider_wall()
    assert form.disposed == 1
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
    from app.plugins.registries.provider_registry import ProviderDef, ProviderRegistry
    from app.widgets.cards.settings.llm_settings_card import LLMSettingsCard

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
    from app.core.modelmeta import models_dev_sync as mds
    from app.widgets.cards.settings.llm_settings_card import LLMSettingsCard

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
    from app.widgets.cards.settings.web_pages import models, providers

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
    assert "WebDragSort.attach" in mjs
    assert "mw-drag-handle" in mjs
    assert "mw-move-btn" not in mjs and "▲" not in mjs and "▼" not in mjs
    assert "pe:model:enabled" not in mjs
    assert "mw-switch" not in mjs and "mw-switch" not in mstyle
    assert "max-height: 300px" not in mstyle
    start = mstyle.index(".mw-list {")
    block = mstyle[start : mstyle.index("}", start)]
    assert "overflow" not in block and "max-height" not in block
    # 思考强度：自动增高的多行输入框（避免 Servo 横向滚动看不到光标）+ 默认思考强度下拉
    assert "默认思考强度" in mjs
    assert "mw-effort-input" in mjs and "mw-effort-input" in mstyle
    assert 'el("textarea"' in mjs
    assert "mw-effort-mirror" in mjs and "mw-effort-mirror" in mstyle
    assert "default_effort" in mjs
    assert "mw-adv-select-host" in mstyle
    assert "min-height: 2.4em" in mstyle


def test_model_search_locks_pane_height_to_avoid_scroll_reset():
    """搜索过滤不得改变整页高度：缩水会把外层滚动条值钳死且回涨不回填。

    JS 侧在过滤前用双栏区当前高度设 min-height，并加 is-searching 让列表
    不再 flex 撑满（结果/空态提示贴顶）；清空搜索后释放回真实内容高度。
    """
    from app.widgets.cards.settings.web_pages import models

    js = models.SCRIPT
    style = models.STYLE
    assert ".mw-panes.is-searching .mw-list" in style
    assert "flex: 0 0 auto" in style
    assert "function syncSearchHeightLock()" in js
    assert "panes.style.minHeight =" in js
    assert "getBoundingClientRect().height" in js
    assert 'panes.classList.add("is-searching")' in js
    assert 'panes.classList.remove("is-searching")' in js
    for fn in ("function renderAvailable()", "function renderChosen()"):
        start = js.index(fn)
        lock = js.index("syncSearchHeightLock();", start)
        wipe = js.index('.textContent = "";', start)
        assert lock < wipe, f"{fn} 必须在清空重建前先测量并锁定高度"


def test_system_web_drag_sort_shared_by_start_page_and_models():
    from app.widgets import web_drag_sort, workbench_start_page
    from app.widgets.cards.settings.web_pages import build_document_parts, models

    assert "window.WebDragSort" in web_drag_sort.SCRIPT
    assert "wds-dragging" in web_drag_sort.STYLE
    assert "wds-placeholder" in web_drag_sort.STYLE
    # 拖拽柄必须是纯 CSS 点阵：Servo 重绘会丢掉内联 SVG，拖拽时其他柄会消失
    assert "wds-grip" in web_drag_sort.STYLE
    assert "gripHtml" in web_drag_sort.SCRIPT
    assert "gripSvg" not in web_drag_sort.SCRIPT
    assert "gripSvg" not in workbench_start_page._START_JS
    from app.widgets.cards.settings.web_pages import providers as providers_mod

    for mod in (providers_mod, models):
        assert "gripHtml" in mod.SCRIPT
        assert "gripSvg" not in mod.SCRIPT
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
    assert "WebDragSort.attach" in models.SCRIPT
    # 拖拽浮层必须不透明，避免下层文字透出重叠
    assert "var(--drag-bg" in web_drag_sort.STYLE
    assert "opacity: 1 !important" in web_drag_sort.STYLE

    from app.widgets.cards.settings import context_pipeline_page as ctx_mod

    assert "WebDragSort.attach" in ctx_mod._SCRIPT
    assert "gripHtml" in ctx_mod._SCRIPT
    assert "gripSvg" not in ctx_mod._SCRIPT
    assert "handleSelector:'[data-grip]'" in ctx_mod._SCRIPT
    assert "action('reorder:'" in ctx_mod._SCRIPT
    assert "let drag=" not in ctx_mod._SCRIPT
    assert ".cpw-step.dragging" not in ctx_mod._STYLE


def test_provider_list_move_only_within_same_group(monkeypatch, qapp):
    import qfluentwidgets
    from PyQt5.QtCore import QObject

    from app.utils.config import Settings
    from app.widgets.cards.settings.llm_settings_card import _ProviderListBridge

    providers = {
        "a": {"provider_name": "DeepSeek"},
        "oauth": {"provider_name": "OAuthOne"},
        "b": {"provider_name": "Moonshot"},
    }

    class _FakeCfg:
        llm_saved_providers = SimpleNamespace(value=providers)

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

    monkeypatch.setattr(qfluentwidgets, "qconfig", _QConfig())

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
    from app.widgets.cards import global_card_controller as cmod
    from app.widgets.cards.settings import provider_edit_web_card as edit_mod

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
    from app import main_widget as mw_mod

    calls = []

    class _CC:
        def open_provider_workspace(self, view, config_id="", provider_info=None):
            calls.append((view, config_id, provider_info))

    fake_cc = _CC()
    monkeypatch.setattr(
        "app.widgets.cards.global_card_controller.get_global_card_controller",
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
    from app.plugins.registries.provider_registry import ProviderDef, ProviderRegistry
    from app.utils.config import Settings
    from app.widgets.cards.settings import provider_edit_web_card as mod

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
