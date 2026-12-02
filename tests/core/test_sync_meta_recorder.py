# -*- coding: utf-8 -*-
"""同步元数据记账器回归"""

import json

from app.core.sync.meta_recorder import SyncMetaRecorder, load_state, merge_clock


CONFIG = {
    "UI": {"FontSize": "12"},
    "LLM": {"SavedProviders": {"p1": {"name": "x"}}},
    "MCP": {"Servers": [{"name": "a", "cmd": "1"}]},
}


def _recorder(config=None):
    r = SyncMetaRecorder()
    r.attach(config if config is not None else CONFIG, "{}")
    r.seed_missing()
    return r


def test_seed_missing_creates_entries_for_all_items():
    r = _recorder()
    entries = r.entries()
    assert "UI.FontSize" in entries
    assert "LLM.SavedProviders.p1" in entries
    assert "MCP.Servers.name:a" in entries
    # 集合本身不单独成条目
    assert "LLM.SavedProviders" not in entries


def test_meta_item_excluded_from_entries():
    """SyncMeta 自身不进条目表，否则每次 dump 都会改变自身 hash 导致时间戳自激"""
    r = SyncMetaRecorder()
    r.attach(
        {"System": {"SyncMeta": '{"clock":3}', "Other": 1}, "UI": {"FontSize": "12"}},
        '{"clock":3}',
    )
    r.seed_missing()
    assert "System.SyncMeta" not in r.entries()
    assert "System.Other" in r.entries()


def test_gitee_local_credentials_excluded_from_entries():
    """Gitee 设备本地凭证不进条目表：上传已剔除，留条目只会制造假更新"""
    r = SyncMetaRecorder()
    r.attach(
        {
            "Gitee": {
                "UserToken": "tok",
                "UserRefreshToken": "rtok",
                "TokenExpiresAt": 123,
                "Bound": True,
                "Owner": "someone",
            }
        },
        "{}",
    )
    r.seed_missing()
    entries = r.entries()
    assert "Gitee.UserToken" not in entries
    assert "Gitee.UserRefreshToken" not in entries
    assert "Gitee.TokenExpiresAt" not in entries
    # 绑定态与 owner 属于跨设备业务配置，仍必须同步
    assert "Gitee.Bound" in entries
    assert "Gitee.Owner" in entries


def test_gitee_token_change_does_not_lift_session_touched():
    """token 轮换不应产生「本次会话改动」条目（否则每轮都被抬到云端之上）"""
    r = SyncMetaRecorder()
    r.attach(
        {"Gitee": {"UserToken": "old", "UserRefreshToken": "old-r", "TokenExpiresAt": 1}},
        "{}",
    )
    r.seed_missing()
    r.on_item_changed("Gitee.UserToken", "old", "new")
    r.on_item_changed("Gitee.UserRefreshToken", "old-r", "new-r")
    r.on_item_changed("Gitee.TokenExpiresAt", 1, 2)
    assert r.lift_session_touched(1000) == []


def test_seed_missing_is_idempotent():
    r = _recorder()
    before = dict(r.entries())
    r.seed_missing()
    assert r.entries() == before


def test_scalar_change_bumps_ts():
    r = _recorder()
    old_ts = r.entries()["UI.FontSize"]["t"]
    r.on_item_changed("UI.FontSize", "12", "14")
    entry = r.entries()["UI.FontSize"]
    assert entry["t"] > old_ts
    assert not entry.get("d")
    assert r.values["UI.FontSize"] == "14"


def test_provider_added_only_new_entry_gets_touch():
    r = _recorder()
    p1_ts = r.entries()["LLM.SavedProviders.p1"]["t"]
    r.on_item_changed(
        "LLM.SavedProviders",
        {"p1": {"name": "x"}},
        {"p1": {"name": "x"}, "p2": {"name": "y"}},
    )
    entries = r.entries()
    assert entries["LLM.SavedProviders.p1"]["t"] == p1_ts
    assert entries["LLM.SavedProviders.p2"]["t"] > p1_ts
    assert not entries["LLM.SavedProviders.p2"].get("d")


def test_provider_removed_writes_tombstone():
    r = _recorder()
    r.on_item_changed(
        "LLM.SavedProviders",
        {"p1": {"name": "x"}, "p2": {"name": "y"}},
        {"p1": {"name": "x"}},
    )
    assert r.entries()["LLM.SavedProviders.p2"]["d"] is True


def test_list_element_removed_writes_tombstone():
    r = _recorder()
    r.on_item_changed("MCP.Servers", [{"name": "a"}, {"name": "b"}], [{"name": "a"}])
    assert r.entries()["MCP.Servers.name:b"]["d"] is True


def test_suppress_blocks_recording():
    r = _recorder()
    before = dict(r.entries())
    with r.suppress():
        r.on_item_changed("UI.FontSize", "12", "20")
    assert r.entries() == before
    assert r.values["UI.FontSize"] == "12"


def test_dump_and_reload_roundtrip():
    r = _recorder()
    r.on_item_changed("UI.FontSize", "12", "14")
    raw = r.dump()
    data = json.loads(raw)
    assert data["version"] == 1
    r2 = SyncMetaRecorder()
    r2.attach({"UI": {"FontSize": "14"}}, raw)
    assert r2.entries()["UI.FontSize"] == r.entries()["UI.FontSize"]
    assert r2.state["clock"] == r.state["clock"]


def test_attach_accepts_dict_and_garbage_state():
    r = SyncMetaRecorder()
    r.attach(CONFIG, {"entries": {"UI.FontSize": {"h": "x", "t": 5}}, "clock": 5})
    assert r.entries()["UI.FontSize"]["t"] == 5
    r2 = SyncMetaRecorder()
    r2.attach(CONFIG, "not json")
    assert r2.entries() == {}
    r2.seed_missing()
    assert "UI.FontSize" in r2.entries()


def test_merge_clock_takes_max():
    assert merge_clock({"clock": 3}, {"clock": 9}) == 9
    assert merge_clock("bad", {"clock": 2}) == 2


def test_replace_entries_keeps_clock_monotonic():
    r = _recorder()
    clock_before = int(r.state["clock"])
    r.replace_entries({"UI.FontSize": {"h": "z", "t": 1}}, 0)
    assert int(r.state["clock"]) >= clock_before
    assert load_state(r.dump())["entries"]["UI.FontSize"]["h"] == "z"


def test_restore_enabled_plugins_marks_new_members_live(monkeypatch):
    """恢复启用名单时新增插件必须打出 live 时间戳（非种子）。

    回归：``_restore_enabled_from_settings`` 曾直接对 ``ConfigItem.value``
    返回的内部 list 做 append，``Settings.set`` 的「值未变化」比较因此恒成立、
    valueChanged 不发，云同步记账器完全看不到新增成员。降级为种子的条目在
    与云端旧墓碑合并时必输（种子 vs 墓碑 → 墓碑胜），插件被静默踢出启用名单，
    UI 上表现为「没停用却显示已停用」。
    """
    from app.plugins.managers.plugin_manager import PluginManager
    from qfluentwidgets.common.config import ConfigItem, QConfig

    class _Cfg(QConfig):
        enabled_plugins = ConfigItem("Plugin", "EnabledPlugins", ["existing"])
        disabled_plugins = ConfigItem("Plugin", "DisabledPlugins", [])

    cfg = _Cfg()
    cfg.set = lambda item, value, save=False, copy=True: _set_like_settings(
        cfg, item, value, save=save
    )
    rec = SyncMetaRecorder()
    rec.attach(cfg.toDict(serialize=False), "{}")
    cfg.enabled_plugins.valueChanged.connect(
        lambda v: rec.on_item_changed("Plugin.EnabledPlugins", rec.values.get("Plugin.EnabledPlugins"), v)
    )
    monkeypatch.setattr(
        "app.utils.config.Settings.get_instance", classmethod(lambda cls: cfg)
    )

    pm = PluginManager.__new__(PluginManager)
    pm._plugins = {"existing": object(), "brand-new": object()}
    pm._restore_enabled_from_settings()

    entries = rec.entries()
    new_entry = entries.get('Plugin.EnabledPlugins."brand-new"')
    assert new_entry is not None, "新增插件必须进条目表"
    assert not new_entry.get("s"), "必须是 live 条目，不能降级成种子（种子会输给云端墓碑）"


def _set_like_settings(cfg, item, value, save=False):
    """复刻 Settings.set 的等值短路语义（qfluentwidgets QConfig.set 同款）。"""
    from copy import deepcopy

    if item.value == value:
        return
    item.value = deepcopy(value)
