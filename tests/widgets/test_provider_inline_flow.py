# -*- coding: utf-8 -*-
"""供应商页内一页式配置（设置页列表↔卡片墙↔编辑/模型表）回归。"""

import json
from types import SimpleNamespace

import pytest
from PyQt5.QtCore import QObject, pyqtSignal
from PyQt5.QtWidgets import QWidget


class _DummyWeb:
    def __init__(self):
        self.hidden = False
        self.shown = False

    def hide(self):
        self.hidden = True
        self.shown = False

    def show(self):
        self.hidden = False
        self.shown = True


class _DummyBridge:
    def __init__(self):
        self.refreshed = 0

    def _refresh_items(self):
        self.refreshed += 1


class _DisposableContent(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.disposed = 0

    def dispose(self):
        self.disposed += 1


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

    def call_js(self, fn, *args):
        self.events.append((fn, args))

    def set_schema(self, schema):
        self.schema = schema
        self.rebuilt += 1

    def push_value(self, key, value):
        self.events.append(("push_value", (key, value)))

    def refresh_style(self):
        pass


def _host_card():
    """用真实页内视图方法 + 哑列表/桥接的轻量宿主。"""
    from app.widgets.cards.settings.llm_settings_card import _ProviderInlineHost

    card = SimpleNamespace()
    card.__dict__.update(
        {
            "providerWebSection": _DummyWeb(),
            "_provider_inline_host": _ProviderInlineHost(),
            "_provider_inline_active": False,
            "_page_widgets": {},
            "llmProviderCard": _DummyBridge(),
            "_scroll_provider_page_to_top": lambda: None,
        }
    )
    return card


def test_provider_inline_host_header_and_callbacks(qapp):
    from app.widgets.cards.settings.llm_settings_card import _ProviderInlineHost

    host = _ProviderInlineHost()
    events = []
    host.set_header("编辑: DeepSeek", on_back=lambda: events.append("back"), on_save=lambda: events.append("save"))
    host.show()
    assert host.title_label.text() == "编辑: DeepSeek"
    assert not host.back_btn.isHidden()
    assert not host.save_btn.isHidden()
    host.back_btn.click()
    host.save_btn.click()
    assert events == ["back", "save"]

    host.set_header("添加供应商", on_back=lambda: events.append("back2"), on_save=None)
    assert host.save_btn.isHidden()
    assert not host.back_btn.isHidden()


def test_provider_inline_host_disposes_content(qapp):
    from app.widgets.cards.settings.llm_settings_card import _ProviderInlineHost

    host = _ProviderInlineHost()
    widget = _DisposableContent()
    host.set_content(widget)
    assert widget.parent() is host.content
    host.clear_content()
    assert widget.disposed == 1
    assert host._content_layout.count() == 0


def test_settings_card_begin_end_inline_toggles_views(qapp):
    from app.widgets.cards.settings.llm_settings_card import LLMSettingsCard

    card = _host_card()
    content = _DisposableContent()
    calls = []
    host = LLMSettingsCard.begin_provider_inline(
        card, "添加供应商", on_back=lambda: calls.append("back"), on_save=lambda: calls.append("save")
    )
    assert host is card._provider_inline_host
    assert card.providerWebSection.hidden is True
    assert host.isVisible() is True or not host.isHidden()
    assert card._provider_inline_active is True
    LLMSettingsCard.set_provider_inline_content(card, content)
    assert card._provider_inline_host._content_layout.count() == 1

    LLMSettingsCard.end_provider_inline(card, refresh=True)
    assert content.disposed == 1
    assert card.providerWebSection.shown is True
    assert card._provider_inline_active is False
    assert card.llmProviderCard.refreshed == 1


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
    assert item["enabled"] is True
    reasoner = next(it for it in row["items"] if it["name"] == "deepseek-reasoner")
    assert reasoner["enabled"] is False

    card._section.events.clear()
    card._dispatch("pe:model:bind:" + json.dumps("new-model", ensure_ascii=False))
    assert card._models[-1] == "new-model"
    assert any(fn == "__setModelWorkspace" for fn, _a in card._section.events)

    card._dispatch("pe:model:bind:" + json.dumps("new-model", ensure_ascii=False))
    assert "new-model" not in card._models

    card._dispatch("pe:model:add:custom-a,custom-b")
    assert card._models[-2:] == ["custom-a", "custom-b"]

    card._dispatch("pe:model:move:" + json.dumps({"name": "custom-b", "delta": -1}))
    assert card._models[-2:] == ["custom-b", "custom-a"]

    card._dispatch("pe:model:enabled:" + json.dumps({"name": "deepseek-reasoner", "enabled": True}))
    assert "deepseek-reasoner" not in card._disabled
    card._dispatch("pe:model:batchbind:" + json.dumps({"names": ["deepseek-chat"], "bind": False}))
    assert "deepseek-chat" not in card._models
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

    # 空值 = 回到自动链：所有声明键移除
    card._apply_model_advanced(
        {"name": "deepseek-chat", "context": None, "max_output": "", "vision": None,
         "thinking": None, "thinking_param": "", "effort": "", "protocol": ""}
    )
    entry2 = fake_settings.llm_model_overrides.value.get("DeepSeek||deepseek-chat", {})
    assert "声明_上下文长度" not in entry2
    assert "协议入口" not in entry2
    card.dispose()


def test_save_flushes_inline_advanced_edits_before_persisting(qapp, monkeypatch):
    card, _fake = _provider_card(monkeypatch)
    card._section._view = object()  # 模拟真实 Servo 页存在
    card._section.events.clear()
    saved = []
    card.saved.connect(lambda name, info: saved.append((name, info.get("name"))))

    card._on_save()
    assert saved == [], "存在 DOM 页时必须先等高级参数冲刷回执"
    flush_calls = [args for fn, args in card._section.events if fn == "__flushModelAdv"]
    assert len(flush_calls) == 1
    token = str(flush_calls[0][0])
    # 重复点击保存不重复排队
    card._on_save()
    assert len([1 for fn, _a in card._section.events if fn == "__flushModelAdv"]) == 1

    card._dispatch("pe:model:adv_flushed:" + token)
    assert saved == [("DeepSeek", "DeepSeek 主配置")]
    card.dispose()


def test_fetch_result_populates_available_not_chosen(qapp, monkeypatch):
    card, _fake = _provider_card(monkeypatch)
    before = list(card._models)
    card._fetch_seq = 5
    card._section.events.clear()
    card._on_fetch_finished(5, True, (["fresh-1", "fresh-2"], ["legacy-x"], "ok", ""))
    assert card._models == before
    assert card._available_models()[:2] == ["fresh-1", "fresh-2"]
    assert "legacy-x" in card._available_models()
    assert card._discovery_status == "ready"
    assert any(fn == "__setModelWorkspace" for fn, _a in card._section.events)
    # 过期 seq 结果丢弃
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
    assert len(fake_calls) == 1, "同地址/密钥不重复自动探测"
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


class _FakeSettingsCard:
    def __init__(self):
        from app.widgets.cards.settings.llm_settings_card import _ProviderInlineHost

        self.providerWebSection = _DummyWeb()
        self.host = _ProviderInlineHost()
        self.llmProviderCard = _DummyBridge()
        self._provider_inline_active = False
        self.header = None
        self.content = None
        self.ended = 0

    def provider_inline_host(self):
        return self.host

    def begin_provider_inline(self, title, *, on_back=None, on_save=None):
        self.providerWebSection.hide()
        self.host.set_header(title, on_back=on_back, on_save=on_save)
        self.host.setVisible(True)
        self._provider_inline_active = True
        self.header = (title, on_back, on_save)
        return self.host

    def set_provider_inline_content(self, widget):
        self.content = widget
        self.host.set_content(widget)

    def end_provider_inline(self, *, refresh=False):
        self.ended += 1
        self.host.clear_content()
        self.host.set_header("", on_back=None, on_save=None)
        self.host.hide()
        self._provider_inline_active = False
        self.providerWebSection.show()
        if refresh:
            self.llmProviderCard._refresh_items()


class _FakeEditForm(QWidget):
    saved = pyqtSignal(str, dict)
    closed = pyqtSignal()

    def __init__(self, provider_name="", provider_info=None, is_new=True, parent=None, preset_provider=""):
        super().__init__(parent)
        self.provider_name = provider_name
        self.provider_info = provider_info
        self.is_new = is_new
        self.preset_provider = preset_provider
        self.save_called = 0

    def _on_save(self):
        self.save_called += 1


def test_controller_inline_add_edit_and_save_path(monkeypatch, qapp):
    from app.widgets.cards import global_card_controller as cmod
    from app.widgets.cards.settings import provider_edit_web_card as edit_mod

    monkeypatch.setattr(edit_mod, "ProviderEditWebCard", _FakeEditForm)
    ctl = cmod.GlobalCardController.__new__(cmod.GlobalCardController)
    fake_settings = _FakeSettingsCard()
    ctl._settings_popup = fake_settings
    ctl._inline_provider_mode = ""
    ctl._inline_provider_is_new = False

    # 添加：页内先出卡片墙
    ctl._show_provider_add_inline()
    picker = fake_settings.content
    assert picker is not None
    assert fake_settings.llmProviderCard.refreshed == 0
    assert fake_settings.header[0] == "添加供应商"
    assert fake_settings.header[2] is None

    # 选中预设 → 同一页内进入编辑表单
    ctl._inline_provider_choose_preset("DeepSeek")
    form = fake_settings.content
    assert isinstance(form, _FakeEditForm)
    assert form.is_new is True
    assert form.preset_provider == "DeepSeek"
    assert fake_settings.header[0] == "添加: DeepSeek"
    assert fake_settings.header[2] == form._on_save

    # 保存：落盘后回到列表并刷新列表
    persisted = []
    refreshed = []
    monkeypatch.setattr(
        ctl, "_persist_provider_edit", lambda name, info, is_new: (persisted.append((name, is_new)) or True, "cfg-1")
    )
    monkeypatch.setattr(ctl, "_refresh_after_provider_save", lambda name: refreshed.append(name))
    form.saved.emit("DeepSeek", {"name": "x"})
    assert persisted == [("DeepSeek", True)]
    assert refreshed == ["DeepSeek"]
    assert fake_settings.ended == 1
    assert fake_settings.llmProviderCard.refreshed == 1

    # 编辑：直接进入页内编辑表单，返回回列表
    ctl._show_provider_edit_inline("cfg-9", {"name": "MyDS", "provider_name": "DeepSeek"})
    form2 = fake_settings.content
    assert isinstance(form2, _FakeEditForm)
    assert form2.is_new is False
    assert fake_settings.header[0] == "编辑: MyDS"
    fake_settings.header[1]()
    assert fake_settings.ended == 2
    assert fake_settings.providerWebSection.shown is True

    # 取消（closed）也回列表
    ctl._show_provider_edit_inline("cfg-9", {"name": "MyDS", "provider_name": "DeepSeek"})
    form3 = fake_settings.content
    form3.closed.emit()
    assert fake_settings.ended == 3
