# -*- coding: utf-8 -*-
"""消息卡内嵌面板槽位（UIPluginRegistry + MessageCard）

不变量：
- 注册/查询/排序（order 升序）
- attach 把面板挂到宿主最新 assistant 卡（卡片侧 ensure_inline_panel 被调用）
- 跨卡迁移：旧卡 remove_inline_panel 被调用，新卡接管
- detach 摘除当前卡实例，不改注册
- unload_plugin 清理该插件的面板注册与实例
"""

import pytest

from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry


class _StubCard:
    """MessageCard 最小替身：只实现槽位消费方需要的两个方法。"""

    def __init__(self, name: str):
        self.name = name
        self.ensured = []
        self.removed = []

    def ensure_inline_panel(self, panel_id):
        self.ensured.append(panel_id)
        return f"panel@{self.name}"

    def remove_inline_panel(self, panel_id):
        self.removed.append(panel_id)


class _StubHost:
    """MainWidget 最小替身：_current_assistant_card + 最新卡查找。"""

    def __init__(self, card=None, cards=None):
        self._current_assistant_card = card
        self._cards = list(cards or [])

    def _find_latest_assistant_card(self):
        return self._cards[-1] if self._cards else None


class _FakePanel:
    pass


def test_register_and_query(fresh_registry):
    fresh_registry.register_card_inline_panel("demo", "panel-b", _FakePanel, order=200)
    fresh_registry.register_card_inline_panel("demo", "panel-a", _FakePanel, order=100)

    assert fresh_registry.get_card_inline_panel("panel-a").plugin_name == "demo"
    assert fresh_registry.get_card_inline_panel("missing") is None
    # order 升序
    assert [i.panel_id for i in fresh_registry.get_card_inline_panels()] == ["panel-a", "panel-b"]


def test_attach_to_latest_card(fresh_registry):
    fresh_registry.register_card_inline_panel("demo", "panel", _FakePanel)
    card = _StubCard("latest")
    host = _StubHost(cards=[card])

    panel = fresh_registry.attach_card_inline_panel("panel", main_widget=host)

    assert panel == "panel@latest"
    assert card.ensured == ["panel"]


def test_attach_prefers_current_assistant_card(fresh_registry):
    fresh_registry.register_card_inline_panel("demo", "panel", _FakePanel)
    current, latest = _StubCard("current"), _StubCard("latest")
    host = _StubHost(card=current, cards=[latest])

    assert fresh_registry.attach_card_inline_panel("panel", main_widget=host) == "panel@current"
    assert current.ensured == ["panel"]
    assert latest.ensured == []


def test_attach_migrates_off_previous_card(fresh_registry):
    fresh_registry.register_card_inline_panel("demo", "panel", _FakePanel)
    first, second = _StubCard("first"), _StubCard("second")

    host = _StubHost(card=first)
    fresh_registry.attach_card_inline_panel("panel", main_widget=host)
    # 宿主切到新卡后再 attach
    host._current_assistant_card = second
    fresh_registry.attach_card_inline_panel("panel", main_widget=host)

    assert first.removed == ["panel"]
    assert second.ensured == ["panel"]


def test_attach_isolated_per_session_and_accepts_explicit_card(fresh_registry):
    """同窗口多会话各自一桶：B 会话 attach 不摘 A 会话卡；显式 card/session_id 可定向"""
    fresh_registry.register_card_inline_panel("demo", "panel", _FakePanel)

    class _Host(_StubHost):
        _window_id = "w1"
        _current_session_id = "sA"

    a1, a2, b1 = _StubCard("a1"), _StubCard("a2"), _StubCard("b1")
    host = _Host(card=a1)
    fresh_registry.attach_card_inline_panel("panel", main_widget=host)

    host._current_session_id = "sB"
    host._current_assistant_card = b1
    fresh_registry.attach_card_inline_panel("panel", main_widget=host)

    assert a1.removed == [], "B 会话 attach 不得摘掉 A 会话卡片上的面板"
    assert b1.ensured == ["panel"]

    # 回到 A 会话的新卡：显式 card/session_id 迁卡只摘同桶旧卡 a1
    fresh_registry.attach_card_inline_panel("panel", main_widget=host, card=a2, session_id="sA")
    assert a1.removed == ["panel"]
    assert a2.ensured == ["panel"]
    assert b1.removed == []


def test_attach_without_card_returns_none(fresh_registry):
    fresh_registry.register_card_inline_panel("demo", "panel", _FakePanel)
    assert fresh_registry.attach_card_inline_panel("panel", main_widget=_StubHost()) is None


def test_attach_unknown_panel_returns_none(fresh_registry):
    assert fresh_registry.attach_card_inline_panel("missing", main_widget=_StubHost()) is None


def test_detach_removes_instance_but_keeps_registration(fresh_registry):
    fresh_registry.register_card_inline_panel("demo", "panel", _FakePanel)
    card = _StubCard("card")
    host = _StubHost(card=card)
    fresh_registry.attach_card_inline_panel("panel", main_widget=host)

    fresh_registry.detach_card_inline_panel("panel")

    assert card.removed == ["panel"]
    assert fresh_registry.get_card_inline_panel("panel") is not None


def test_unload_plugin_cleans_inline_panels(fresh_registry):
    fresh_registry.register_card_inline_panel("demo", "panel", _FakePanel)
    card = _StubCard("card")
    fresh_registry.attach_card_inline_panel("panel", main_widget=_StubHost(card=card))
    # unload 的幂等判定要求插件在 loaded 集合内
    fresh_registry._loaded_plugins.add("demo")

    fresh_registry.unload_plugin("demo")

    assert card.removed == ["panel"]
    assert fresh_registry.get_card_inline_panel("panel") is None


def test_inline_panel_does_not_touch_floating_cards(fresh_registry):
    """内嵌面板与浮动卡是两套注册表，互不影响。"""
    fresh_registry.register_card_inline_panel("demo", "panel", _FakePanel)
    assert fresh_registry.get_floating_cards() == {}


# ──────────────────── 历史回填（会话重载） ────────────────────

class _RestoreCard(_StubCard):
    """带 restore_items 的面板宿主卡：记录回填条目。"""

    def __init__(self, name: str, panel=None):
        super().__init__(name)
        self.panel = panel
        self.restored = []

    def ensure_inline_panel(self, panel_id):
        self.ensured.append(panel_id)
        return self.panel


class _RestorePanel:
    def __init__(self):
        self.items = []

    def restore_items(self, items):
        self.items.extend(items)


def test_hydrate_skips_panel_without_history_loader(fresh_registry):
    """未提供 history_loader 的插件不参与历史回填（不创建空面板）。"""
    fresh_registry.register_card_inline_panel("demo", "panel", _FakePanel)
    card = _RestoreCard("card", _RestorePanel())

    fresh_registry.hydrate_inline_panels(card, [{"role": "tool", "name": "subagent_para"}])

    assert card.ensured == []


def test_hydrate_restores_when_loader_returns_items(fresh_registry):
    fresh_registry.register_card_inline_panel(
        "demo", "panel", _FakePanel, history_loader=lambda batch, host: [{"task_id": "t1"}]
    )
    panel = _RestorePanel()
    card = _RestoreCard("card", panel)

    fresh_registry.hydrate_inline_panels(card, [{"role": "tool"}])

    assert card.ensured == ["panel"]
    assert panel.items == [{"task_id": "t1"}]


def test_hydrate_skips_when_loader_returns_empty(fresh_registry):
    fresh_registry.register_card_inline_panel("demo", "panel", _FakePanel, history_loader=lambda batch, host: [])
    card = _RestoreCard("card", _RestorePanel())

    fresh_registry.hydrate_inline_panels(card, [])

    assert card.ensured == []


def test_hydrate_survives_loader_exception(fresh_registry):
    """插件 loader 抛错不能打断会话渲染，其余面板照常回填。"""

    def _boom(batch, host):
        raise RuntimeError("loader 挂了")

    fresh_registry.register_card_inline_panel("demo", "bad", _FakePanel, order=100, history_loader=_boom)
    fresh_registry.register_card_inline_panel(
        "demo", "good", _FakePanel, order=200, history_loader=lambda batch, host: [{"task_id": "t9"}]
    )
    card = _RestoreCard("card", _RestorePanel())

    fresh_registry.hydrate_inline_panels(card, [])

    assert card.ensured == ["good"]


def test_delayed_history_ignores_replaced_batch_and_unloaded_plugin(fresh_registry):
    callbacks = []
    fresh_registry.register_card_inline_panel(
        "demo", "panel", _FakePanel, history_loader=lambda batch, host: callbacks.append
    )
    panel = _RestorePanel()
    card = _RestoreCard("card", panel)
    for name in ("old", "new"):
        fresh_registry.hydrate_inline_panels(card, [name])
    assert not card.ensured
    callbacks[1](["new"])
    callbacks[0](["old"])
    assert panel.items == ["new"]
    fresh_registry._loaded_plugins.add("demo")
    fresh_registry.hydrate_inline_panels(card, ["removed"])
    fresh_registry.unload_plugin("demo")
    callbacks[2](["removed"])
    assert panel.items == ["new"]
