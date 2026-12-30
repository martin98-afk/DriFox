# -*- coding: utf-8 -*-
"""commands 按插件 source 精准化（方案 A）测试

覆盖：
1. reload_plugin_commands("a") 只清 A 插件命令，B 插件命令对象 id 不变
2. 同名命令双 source：删一留一
3. _plugin_name_of_md 三分支（commands / agents / 其他）
4. 缓存 roundtrip 保留 source
"""

import json

import pytest


@pytest.fixture()
def fresh_cmd_mgr():
    """每用例独立 CommandManager（绕过进程级单例污染）"""
    from plugins.conversation_engine.core.commands.command_manager import CommandManager, CommandType

    mgr = CommandManager()
    return mgr, CommandType


# ── ① 精准重载不动其他插件 ────────────────────────────────────────


def test_reload_plugin_commands_preserves_other_plugin(fresh_cmd_mgr, tmp_path, monkeypatch):
    from plugins.conversation_engine.core.commands import builtin_commands as bc
    from plugins.conversation_engine.core.commands.command_manager import CommandManager

    mgr, CT = fresh_cmd_mgr
    monkeypatch.setattr(CommandManager, "get_instance", classmethod(lambda cls: mgr))

    # 两个插件各注册一条命令
    mgr.register(name="cmd_a", command_type=CT.FUNCTION, description="A", source="plugin:a")
    mgr.register(name="cmd_b", command_type=CT.FUNCTION, description="B", source="plugin:b")
    b_before = mgr.get_command("cmd_b")

    # 只有插件 a 有命令目录
    (tmp_path / "plugin-a" / "commands").mkdir(parents=True)
    (tmp_path / "plugin-a" / "commands" / "cmd_a.md").write_text(
        "---\ndescription: A new\n---\nbody\n", encoding="utf-8"
    )

    monkeypatch.setattr(
        "plugins.extension_host.managers.plugin_manager.PluginManager.is_initialized",
        lambda self: True,
    )
    monkeypatch.setattr(
        "plugins.extension_host.managers.plugin_manager.PluginManager.get_command_files_for_plugin",
        lambda self, name: (
            [tmp_path / "plugin-a" / "commands" / "cmd_a.md"] if name == "a" else []
        ),
    )
    monkeypatch.setattr(bc, "_rebind_command_shortcuts", lambda: None)

    count = bc.reload_plugin_commands("a")

    assert count == 1
    # B 插件的命令对象未被触碰（同一实例）
    assert mgr.get_command("cmd_b") is b_before
    # A 的 description 已更新
    assert mgr.get_command("cmd_a").description == "A new"


def test_reload_plugin_commands_removed_plugin_only_clears(fresh_cmd_mgr, tmp_path, monkeypatch):
    """插件目录已删除：只清不注册，无需调用方特判"""
    from plugins.conversation_engine.core.commands import builtin_commands as bc
    from plugins.conversation_engine.core.commands.command_manager import CommandManager

    mgr, CT = fresh_cmd_mgr
    monkeypatch.setattr(CommandManager, "get_instance", classmethod(lambda cls: mgr))

    mgr.register(name="gone", command_type=CT.FUNCTION, description="G", source="plugin:gone")
    mgr.register(name="stay", command_type=CT.FUNCTION, description="S", source="plugin:other")

    monkeypatch.setattr(
        "plugins.extension_host.managers.plugin_manager.PluginManager.is_initialized",
        lambda self: True,
    )
    monkeypatch.setattr(
        "plugins.extension_host.managers.plugin_manager.PluginManager.get_command_files_for_plugin",
        lambda self, name: [],
    )
    monkeypatch.setattr(bc, "_rebind_command_shortcuts", lambda: None)

    count = bc.reload_plugin_commands("gone")

    assert count == 0
    assert not mgr.has_command("gone")
    assert mgr.has_command("stay")


# ── ② 同名命令双 source ───────────────────────────────────────────


def test_unregister_source_same_name_different_type_keeps_other(fresh_cmd_mgr):
    """同名不同类型、不同 source：删一个来源不影响另一个。

    注：``_commands[name][type]`` 是单键结构，同类型下后注册者整体覆盖先注册者
    （含 source），故「同名双 source 删一留一」只在不同 CommandType 间成立。
    """
    from plugins.conversation_engine.core.commands.command_manager import CommandType

    mgr, CT = fresh_cmd_mgr
    mgr.register(name="review", command_type=CT.PROMPT, description="builtin-prompt", source="")
    mgr.register(name="review", command_type=CT.FUNCTION, description="plugin-func", source="plugin:x")

    assert mgr.unregister_source("plugin:x") == ["review"]
    # 插件的 FUNCTION 条目被摘，内置的 PROMPT 条目保留
    assert mgr.has_command("review")
    assert mgr.get_command("review").source == ""


def test_unregister_source_same_type_overwrite_replaces_source(fresh_cmd_mgr):
    """同类型同名：插件注册整体覆盖内置，卸载后名字一并消失（单键模型）。"""
    from plugins.conversation_engine.core.commands.command_manager import CommandType

    mgr, CT = fresh_cmd_mgr
    mgr.register(name="dup", command_type=CT.FUNCTION, description="builtin", source="")
    mgr.register(name="dup", command_type=CT.FUNCTION, description="plugin", source="plugin:x")

    assert mgr.unregister_source("plugin:x") == ["dup"]
    assert not mgr.has_command("dup")


def test_unregister_source_removes_name_when_last_source(fresh_cmd_mgr):
    from plugins.conversation_engine.core.commands.command_manager import CommandType

    mgr, CT = fresh_cmd_mgr
    mgr.register(name="only", command_type=CT.FUNCTION, description="x", source="plugin:y")

    assert mgr.unregister_source("plugin:y") == ["only"]
    assert not mgr.has_command("only")


def test_names_by_source_dedups_multi_type(fresh_cmd_mgr):
    """同名多类型同 source：names_by_source 只返回一个名字"""
    from plugins.conversation_engine.core.commands.command_manager import CommandType

    mgr, CT = fresh_cmd_mgr
    mgr.register(name="multi", command_type=CT.FUNCTION, description="f", source="plugin:z")
    mgr.register(name="multi", command_type=CT.PROMPT, description="p", source="plugin:z")

    assert mgr.names_by_source("plugin:z") == ["multi"]
    # unregister 后两个类型一起走
    assert mgr.unregister_source("plugin:z") == ["multi"]
    assert not mgr.has_command("multi")


def test_register_source_does_not_inherit_old_value(fresh_cmd_mgr):
    """同名覆盖时 source 必须取新值（不走旧值保留逻辑）"""
    from plugins.conversation_engine.core.commands.command_manager import CommandType

    mgr, CT = fresh_cmd_mgr
    mgr.register(name="s", command_type=CT.FUNCTION, description="a", source="plugin:old")
    # 热重载后新条目 source 变化
    mgr.register(name="s", command_type=CT.FUNCTION, description="b", source="plugin:new")

    assert mgr.get_command("s").source == "plugin:new"
    assert mgr.unregister_source("plugin:old") == []
    assert mgr.unregister_source("plugin:new") == ["s"]


# ── ③ _plugin_name_of_md 三分支 ───────────────────────────────────


def test_plugin_name_of_md_commands_branch():
    from plugins.conversation_engine.core.commands.builtin_commands import _plugin_name_of_md

    p = _plugin_name_of_md("D:/plugins/my-plugin/commands/foo.md")
    assert p == "plugin:my-plugin"


def test_plugin_name_of_md_agents_branch():
    from plugins.conversation_engine.core.commands.builtin_commands import _plugin_name_of_md

    p = _plugin_name_of_md("D:/plugins/my-plugin/agents/bar.md")
    assert p == "plugin:my-plugin"


def test_plugin_name_of_md_other_returns_empty():
    from plugins.conversation_engine.core.commands.builtin_commands import _plugin_name_of_md

    # 非 commands/agents 父目录 → 主程序内置
    assert _plugin_name_of_md("D:/plugins/my-plugin/README.md") == ""
    assert _plugin_name_of_md("D:/plugins/my-plugin/skills/foo.md") == ""
    # 路径过短
    assert _plugin_name_of_md("foo.md") == ""


# ── ④ 缓存 roundtrip 保留 source ──────────────────────────────────


def test_cache_roundtrip_preserves_source(tmp_path, monkeypatch):
    """缓存 roundtrip 必须经生产序列化路径保留 source（#25 问题 2 重写）。

    旧版本用例自造 serialized list，绕开了 _register_builtin_agents_as_commands
    → _save_cache 的真实链路，正是「序列化漏 source」漏网的原因。本用例改为：
    临时插件 agents/*.md → _register_builtin_agents_as_commands（生产注册+返回
    元数据）→ _save_cache（生产序列化）→ _try_load_cache → _register_from_cached_*，
    全链路断言 source 存活。
    """
    from plugins.conversation_engine.core.commands import builtin_commands as bc
    from plugins.conversation_engine.core.commands.command_manager import CommandManager

    monkeypatch.setattr(bc, "_get_cache_file", lambda: tmp_path / "commands_cache.json")

    # 临时插件：commands + agents 各一个 .md（plugin 名从路径推导 source）
    pdir = tmp_path / "roundtrip-plugin"
    (pdir / "commands").mkdir(parents=True)
    (pdir / "agents").mkdir(parents=True)
    (pdir / "commands" / "rt_cmd.md").write_text(
        "---\ndescription: roundtrip cmd\ntype: prompt\n---\nbody\n", encoding="utf-8"
    )
    (pdir / "agents" / "rt_agent.md").write_text(
        "---\ndescription: roundtrip agent\n---\nagent body\n", encoding="utf-8"
    )

    # 生产注册路径：patch 文件源到临时插件目录
    monkeypatch.setattr(bc, "_get_command_sources", lambda: [pdir / "commands" / "rt_cmd.md"])
    monkeypatch.setattr(bc, "_get_agent_files", lambda: [pdir / "agents" / "rt_agent.md"])

    mgr = CommandManager()
    commands = bc._load_commands_from_plugins(mgr)
    agents = bc._register_builtin_agents_as_commands(mgr)
    assert len(commands) == 1 and len(agents) == 1

    # 注册态 source 已正确（生产注册路径）
    assert mgr.get_command("rt_cmd").source == "plugin:roundtrip-plugin"
    assert mgr.get_command("rt_agent").source == "plugin:roundtrip-plugin"

    # 生产序列化路径（register_all_commands 同款两段）→ 落盘 → 读回
    serialized_commands = [
        {
            "name": c["name"],
            "type": c["type"],
            "description": c.get("description", ""),
            "argument_hint": c.get("argument_hint", ""),
            "prompt_text": c.get("prompt_text", ""),
            "parameters": bc._serialize_params(c.get("parameters", [])),
            "shortcut": c.get("shortcut", ""),
            "prompt_sections": c.get("prompt_sections", {}),
            "source": c.get("source", ""),
        }
        for c in commands
    ]
    serialized_agents = [
        {
            "name": a["name"],
            "description": a.get("description", ""),
            "prompt_text": a.get("prompt_text", ""),
            "source": a.get("source", ""),
        }
        for a in agents
    ]
    bc._save_cache("rt-key", serialized_commands, serialized_agents)

    loaded = bc._try_load_cache("rt-key")
    assert loaded is not None
    # 落盘数据本身须含 source（#25 问题 1 的直接断言点）
    assert loaded["commands"][0]["source"] == "plugin:roundtrip-plugin"
    assert loaded["agents"][0]["source"] == "plugin:roundtrip-plugin"

    # 读回重注册（模拟重启走缓存）
    mgr2 = CommandManager()
    n1 = bc._register_from_cached_commands(mgr2, loaded["commands"])
    n2 = bc._register_from_cached_agents(mgr2, loaded["agents"])
    assert (n1, n2) == (1, 1)
    assert mgr2.get_command("rt_cmd").source == "plugin:roundtrip-plugin"
    assert mgr2.get_command("rt_agent").source == "plugin:roundtrip-plugin"
    # 按源清理对缓存回灌的条目生效（问题 1 的「按源清理失效」回归点）
    assert mgr2.unregister_source("plugin:roundtrip-plugin") == ["rt_cmd", "rt_agent"]
    assert not mgr2.has_command("rt_cmd")
    assert not mgr2.has_command("rt_agent")


def test_cache_version_bumped_to_6():
    """_CACHE_VERSION 必须已升（旧缓存无 source 字段，不升会读到脏数据）"""
    from plugins.conversation_engine.core.commands import builtin_commands as bc

    assert bc._CACHE_VERSION == 6


@pytest.mark.parametrize("reload", [False, True])
def test_command_signature_and_registration_share_one_directory_scan(tmp_path, monkeypatch, reload):
    from unittest.mock import Mock

    from plugins.conversation_engine.core.commands import builtin_commands as commands
    from plugins.conversation_engine.core.commands.command_manager import CommandManager
    from tools.eol_guard import write_text_keep_eol

    file = tmp_path / "demo" / "commands" / "original.md"
    file.parent.mkdir(parents=True)
    write_text_keep_eol(file, "---\ndescription: 示例\ntype: prompt\n---\n正文")
    sources = Mock(side_effect=[[file]])
    agents = Mock(side_effect=[[]])
    manager = CommandManager()
    monkeypatch.setattr(CommandManager, "_instance", manager)
    monkeypatch.setattr(commands, "_registered", False)
    monkeypatch.setattr(commands, "_last_reload_time", 0)
    monkeypatch.setattr(commands, "_last_source_key", None)
    monkeypatch.setattr(commands, "_get_command_sources", sources)
    monkeypatch.setattr(commands, "_get_agent_files", agents)
    monkeypatch.setattr(commands, "_get_cache_file", lambda: tmp_path / "commands_cache.json")
    monkeypatch.setattr(commands, "event_bus", Mock())
    if reload:
        assert commands.reload_all_commands()
    else:
        commands.register_all_commands()
    sources.assert_called_once_with()
    agents.assert_called_once_with()
    assert manager.get_command("original").prompt_text == "正文"
