"""首次加载与会话切换共用来源签名，缓存回灌的命令彼此隔离。"""

import json
import os
from pathlib import Path
from unittest.mock import Mock, call

import pytest

from plugins.session_backend.core.commands import builtin_commands as commands
from plugins.session_backend.core.commands.command_manager import CommandManager, CommandType
from plugins.session_backend.core.conversation import agent as agent_module
from tools.eol_guard import write_text_keep_eol


@pytest.fixture
def catalog(monkeypatch, tmp_path):
    manager = CommandManager()
    bus = Mock()
    command = tmp_path / "demo" / "commands" / "run.md"
    command.parent.mkdir(parents=True)
    write_text_keep_eol(
        command,
        "---\ndescription: 运行\nparameters:\n  - name: --kind=\n    enum: [a, b]\n---\n正文",
    )
    agents = [tmp_path / "demo" / "agents" / f"{name}.md" for name in ("alpha", "beta")]
    agents[0].parent.mkdir(parents=True)
    for agent in agents:
        write_text_keep_eol(agent, f"---\ndescription: {agent.stem}\n---\n说明")
    files = [command]
    monkeypatch.setattr(CommandManager, "_instance", manager)
    monkeypatch.setattr(commands, "event_bus", lambda: bus)
    monkeypatch.setattr(commands, "_registered", False)
    monkeypatch.setattr(commands, "_last_source_key", None)
    monkeypatch.setattr(commands, "_last_reload_time", 0)
    monkeypatch.setattr(commands, "_get_command_sources", lambda: files)
    monkeypatch.setattr(commands, "_get_agent_files", lambda: agents)
    monkeypatch.setattr(commands, "_get_cache_file", lambda: tmp_path / "cache.json")
    return manager, files, bus


@pytest.mark.parametrize("from_disk_cache", [False, True])
def test_first_history_switch_keeps_unchanged_commands_and_allows_real_reload(catalog, monkeypatch, from_disk_cache):
    manager, files, bus = catalog
    if from_disk_cache:
        commands.register_all_commands()
        monkeypatch.setattr(commands, "_registered", False)
        monkeypatch.setattr(commands, "_last_source_key", None)
        bus.reset_mock()
    commands.register_all_commands()
    initial = manager.get_command("run")
    assert initial.parameters[0].value_options == ["a", "b"]
    assert initial.source == "plugin:demo"
    assert not commands.reload_all_commands(only_if_changed=True)
    assert manager.get_command("run") is initial
    bus.publish.assert_called_once_with("command.definitions.changed")

    added = files[0].with_name("new.md")
    write_text_keep_eol(added, "---\ndescription: 新命令\n---\n正文")
    files.append(added)
    assert commands.reload_all_commands()
    assert manager.get_command("new").description == "新命令"
    assert bus.publish.call_args_list[-2:] == [call("command.definitions.changed"), call("command.bindings.changed")]
    assert not commands.reload_all_commands()


def test_noop_signature_check_does_not_debounce_a_real_reload(catalog, monkeypatch):
    manager, files, _ = catalog
    assert commands.reload_all_commands()
    monkeypatch.setattr(commands, "_last_reload_time", 0)
    assert not commands.reload_all_commands(only_if_changed=True)
    files.clear()
    assert commands.reload_all_commands()
    assert not manager.has_command("run")
    assert manager.has_command("alpha")


def test_cached_agent_parameters_are_independent(catalog, monkeypatch):
    manager, _, _ = catalog
    commands.register_all_commands()
    monkeypatch.setattr(commands, "_registered", False)
    commands.register_all_commands()
    alpha = manager.get_command("alpha")
    beta = manager.get_command("beta")
    alpha.parameters[0].value_options.append("demo")
    assert beta.parameters[0].value_options == []
    alpha.parameters.clear()
    assert beta.parameters


@pytest.mark.parametrize("quote", ['"', "'"])
def test_model_with_spaces_follows_same_quoting_in_selection_and_subagent(quote):
    manager = CommandManager()
    manager.register("build", CommandType.AGENT)
    model = "Azure OpenAI:gpt-4o"
    flags = f"--model={quote}{model}{quote}\t--with-context"
    assert manager.parse_param_value(flags, "--model=") == model
    assert manager.parse_param_value(flags, "--model") == model
    result = manager.execute(f"/build\t--subagent {flags}\n检查项目")
    assert result.type is CommandType.SUBAGENT
    assert result.subagent_model_value == model
    assert result.subagent_with_context
    assert result.subagent_task == "检查项目"


def test_embedded_or_quoted_options_never_trigger_subagent_or_prompt_sections():
    manager = CommandManager()
    manager.register("build", CommandType.AGENT)
    text = '/build path--model=wrong --name="v --subagent --foo --model=shadow 2" --subagents --quiet --model=right'
    assert manager.parse_active_params(text) == {"--name=", "--subagents", "--quiet", "--model="}
    assert manager.parse_param_value(text, "--model=") == "right"
    assert manager.execute(text).type is CommandType.AGENT
    assert manager.parse_active_params("--kind --kind=") == {"--kind="}
    assert manager.parse_param_value("--kind=", "--kind") is None


@pytest.mark.parametrize("bad_cache", [[], {"commands": [{"name": "ghost", "type": "prompt"}, {}]}])
def test_broken_cache_is_fully_replaced_from_source(catalog, bad_cache):
    manager, files, _ = catalog
    if isinstance(bad_cache, dict):
        key = commands._compute_cache_key(commands._collect_all_source_files(files, commands._get_agent_files()))
        bad_cache = {**bad_cache, "cache_key": key, "agents": []}
    write_text_keep_eol(commands._get_cache_file(), json.dumps(bad_cache))
    commands.register_all_commands()
    assert set(manager.get_command_names()) == {"alpha", "beta", "run"}


def test_agent_command_toggle_targets_the_requested_plugin(catalog, tmp_path):
    manager, _, _ = catalog
    other = tmp_path / "other" / "agents" / "alpha.md"
    other.parent.mkdir(parents=True)
    write_text_keep_eol(other, "---\ndescription: 另一个\n---\n说明")
    commands._get_agent_files().append(other)
    assert commands.set_agent_command_enabled("alpha", "other", True)
    assert manager.get_command("alpha").source == "plugin:other"
    assert not commands.set_agent_command_enabled("alpha", "demo", False)
    assert manager.get_command("alpha").description == "另一个"


@pytest.fixture
def agent_manager(monkeypatch):
    monkeypatch.setattr(agent_module, "_agent_file_cache", {})
    monkeypatch.setattr(agent_module, "_plugin_agent_item_enabled", lambda plugin, name: True)
    monkeypatch.setattr(agent_module.AgentManager, "_load_agents", lambda self: None)
    return agent_module.AgentManager()


@pytest.mark.parametrize("suffix", ["md", "yaml"])
def test_failed_agent_reparse_cannot_resurrect_stale_definition(agent_manager, tmp_path, suffix, monkeypatch):
    path = tmp_path / f"demo.{suffix}"
    fields = "name: demo\ndescription: 内容\nmode: subagent\n"
    write_text_keep_eol(path, f"---\n{fields}---\n说明" if suffix == "md" else fields)
    agent_manager._load_agents_from_dir(tmp_path, "p")
    assert "demo" in agent_manager._agents
    agent_manager.set_agent_item_enabled("p", "demo", False)
    changed = path.stat().st_mtime + 10
    write_text_keep_eol(path, "broken: [")
    os.utime(path, (changed, changed))
    agent_manager._load_agents_from_dir(tmp_path, "p")
    monkeypatch.setattr(agent_manager, "reload_plugin_agents", lambda name: 0)
    assert not agent_manager.set_agent_item_enabled("p", "demo", True)
    assert "demo" not in agent_manager._agents


def test_disabling_duplicate_agent_preserves_the_original_owner(agent_manager, tmp_path):
    write_text_keep_eol(tmp_path / "one.md", "---\ndescription: 首次\nmode: subagent\n---\n说明")
    agent_manager._load_agents_from_dir(tmp_path, "p")
    agent_manager._load_agents_from_dir(tmp_path, "q")
    original = agent_manager._agents["one"]
    agent_manager.set_agent_item_enabled("q", "one", False)
    assert agent_manager._agents["one"] is original


def test_agent_reenabled_after_cache_creation_returns_on_next_start(catalog, monkeypatch):
    from plugins.session_backend import dependencies

    manager, _, _ = catalog
    disabled = {"alpha"}
    items = Mock()
    items.is_item_enabled.side_effect = lambda plugin, kind, name: name not in disabled
    monkeypatch.setattr(dependencies, "extensions_components", items)
    commands.register_all_commands()
    assert manager.has_command("beta") and not manager.has_command("alpha")
    disabled.clear()
    monkeypatch.setattr(commands, "_registered", False)
    commands.register_all_commands()
    assert manager.has_command("alpha")


def test_contributed_prompt_accepts_tabs_and_newlines(monkeypatch):
    from plugins.session_backend import dependencies

    registry = Mock()
    registry.ContributionRegistry.get_instance.return_value.get_command.return_value = {"prompt_text": "分析"}
    monkeypatch.setattr(dependencies, "contribution_registry", registry)
    result = CommandManager().execute("/contributed\n检查 参数")
    assert result.remainder == "检查 参数"
    assert result.replacement.endswith("检查 参数")


@pytest.mark.parametrize("only_if_changed", [False, True])
def test_last_agent_disabled_clears_commands_but_unavailable_sources_keep_them(catalog, monkeypatch, only_if_changed):
    from plugins.session_backend import dependencies

    manager, files, _ = catalog
    files.clear()
    agents = commands._get_agent_files()
    agents.pop()
    items = Mock()
    items.is_item_enabled.return_value = True
    monkeypatch.setattr(dependencies, "extensions_components", items)
    commands.register_all_commands()
    assert manager.get_command_names() == ["alpha"]

    path = agents.pop()
    assert not commands.reload_all_commands(only_if_changed=only_if_changed)
    assert manager.get_command_names() == ["alpha"]

    agents.append(path)
    items.is_item_enabled.return_value = False
    assert commands.reload_all_commands(only_if_changed=only_if_changed)
    assert manager.get_command_names() == []
    assert json.loads(commands._get_cache_file().read_text())["agents"] == []


@pytest.mark.parametrize("cached", [False, True])
def test_command_reload_preserves_agent_files_but_removes_deleted_commands(catalog, monkeypatch, cached):
    from plugins.session_backend import dependencies

    manager, files, _ = catalog
    legacy = files[0].with_name("legacy.md")
    write_text_keep_eol(legacy, "---\ndescription: 旧命令\ntype: agent\n---\n说明")
    files.append(legacy)
    pm = Mock()
    pm.is_initialized.return_value = True
    pm.get_command_files_for_plugin.return_value = files
    monkeypatch.setattr(dependencies, "extensions_manager", lambda: pm)
    commands.register_all_commands()
    if cached:
        monkeypatch.setattr(commands, "_registered", False)
        commands.register_all_commands()
    assert manager.get_command("legacy").type is CommandType.AGENT
    original = manager.get_command("alpha")
    assert commands.reload_plugin_commands("demo") == 2
    assert not commands.reload_all_commands(only_if_changed=True)
    assert manager.get_command("alpha") is original and manager.has_command("beta")

    files.pop()
    assert commands.reload_plugin_commands("demo") == 1
    assert set(manager.get_command_names()) == {"alpha", "beta", "run"}
    files.clear()
    pm.has_plugin.return_value = False
    assert commands.reload_plugin_commands("demo") == 0
    assert not manager.get_command_names()


@pytest.mark.parametrize("missing", ["command", "agent"])
def test_failed_first_read_does_not_cache_partial_definitions(catalog, monkeypatch, missing):
    manager, files, _ = catalog
    unavailable = files[0] if missing == "command" else commands._get_agent_files()[0]
    read = Path.read_text

    def flaky(path, *args, **kwargs):
        if path == unavailable:
            raise OSError("源文件暂不可读")
        return read(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "read_text", flaky)
        commands.register_all_commands()
    assert not manager.has_command(unavailable.stem)
    assert not commands._get_cache_file().exists()
    assert commands.reload_all_commands(only_if_changed=True)
    assert set(manager.get_command_names()) == {"alpha", "beta", "run"}


def test_incomplete_disk_cache_is_rebuilt_from_the_same_file_list(catalog, monkeypatch):
    manager, _, _ = catalog
    commands.register_all_commands()
    cache = commands._get_cache_file()
    data = json.loads(cache.read_text())
    data["commands"].clear()
    write_text_keep_eol(cache, json.dumps(data))
    monkeypatch.setattr(commands, "_registered", False)
    commands.register_all_commands()
    assert manager.has_command("run")
    assert len(json.loads(cache.read_text())["commands"]) == 1


@pytest.mark.parametrize("failure", ["unavailable", "read_error"])
def test_agent_folder_reload_keeps_type_agent_commands_and_retries_missing_files(catalog, monkeypatch, failure):
    manager, files, _ = catalog
    legacy = files[0].with_name("legacy.md")
    write_text_keep_eol(legacy, "---\ndescription: 旧命令\ntype: agent\n---\n说明")
    files.append(legacy)
    commands.register_all_commands()
    existing = manager.get_command("legacy")
    assert commands.reload_agent_commands() == 2
    assert not commands.reload_all_commands(only_if_changed=True)
    assert manager.get_command("legacy") is existing
    with monkeypatch.context() as patch:
        if failure == "unavailable":
            patch.setattr(commands, "_get_agent_files", lambda: [])
        else:
            patch.setattr(Path, "read_text", Mock(side_effect=OSError("读取失败")))
        assert commands.reload_agent_commands() == 0
    assert manager.get_command("legacy") is existing
    assert commands.reload_all_commands(only_if_changed=True)
    assert set(manager.get_command_names()) == {"alpha", "beta", "legacy", "run"}


@pytest.mark.parametrize("suffix", ["md", "yaml"])
@pytest.mark.parametrize("operation", ["reload", "enable", "remove"])
def test_agent_cache_checks_disk_on_reload_and_enable(agent_manager, tmp_path, monkeypatch, suffix, operation):
    from types import SimpleNamespace
    from plugins.session_backend import dependencies

    plugin = SimpleNamespace(name="demo", path=tmp_path)
    pm = Mock(is_enabled=lambda name: True, is_component_enabled=lambda name, kind: True, get_plugin=lambda name: plugin)
    monkeypatch.setitem(vars(dependencies), "extensions_manager", lambda: pm)
    folder = tmp_path / "agents"
    folder.mkdir()
    path = folder / f"probe.{suffix}"
    fields = "name: probe\ndescription: 旧说明\nmode: subagent\n"
    text = f"---\n{fields}---\n说明" if suffix == "md" else fields
    write_text_keep_eol(path, text)
    agent_manager.reload_plugin_agents("demo")
    assert agent_manager._agents["probe"].description == "旧说明"
    if operation != "reload":
        agent_manager.set_agent_item_enabled("demo", "probe", False)
    if operation == "remove":
        path.unlink()
        assert not agent_manager.set_agent_item_enabled("demo", "probe", True)
        assert "probe" not in agent_manager._agents
        return

    stamp = path.stat()
    replacement = folder / "update"
    write_text_keep_eol(replacement, text.replace("旧说明", "新说明"))
    os.utime(replacement, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    replacement.replace(path)
    if operation == "reload":
        agent_manager.reload_plugin_agents("demo")
    else:
        assert agent_manager.set_agent_item_enabled("demo", "probe", True)
    assert agent_manager._agents["probe"].description == "新说明"


@pytest.mark.parametrize("kind", ["command", "agent"])
@pytest.mark.parametrize("restart", [False, True])
def test_command_cache_detects_same_time_replacement(catalog, monkeypatch, kind, restart):
    manager, files, _ = catalog
    path = files[0] if kind == "command" else commands._get_agent_files()[0]
    commands.register_all_commands()
    old = manager.get_command(path.stem).description
    stamp = path.stat()
    update = path.with_suffix(".update")
    value = "执行" if kind == "command" else "newer"
    write_text_keep_eol(update, path.read_text(encoding="utf-8").replace(old, value))
    assert stamp.st_size == update.stat().st_size
    os.utime(update, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    update.replace(path)
    if restart:
        monkeypatch.setattr(commands, "_registered", False)
        monkeypatch.setattr(commands, "_last_source_key", None)
        commands.register_all_commands()
    else:
        assert commands.reload_all_commands(only_if_changed=True)
    assert manager.get_command(path.stem).description == value


def test_changing_plugin_priority_updates_the_winning_command(catalog, tmp_path):
    manager, files, _ = catalog
    later = tmp_path / "other" / "commands" / "run.md"
    later.parent.mkdir(parents=True)
    write_text_keep_eol(later, "---\ndescription: 另一个\n---\n新的说明")
    files.append(later)
    commands.register_all_commands()
    assert manager.get_command("run").source == "plugin:other"
    files.reverse()
    assert commands.reload_all_commands(only_if_changed=True)
    assert manager.get_command("run").source == "plugin:demo"


def test_plugin_command_does_not_inherit_the_previous_plugins_prompt_or_options():
    manager = CommandManager()
    args = dict(name="run", command_type=CommandType.PROMPT, source="plugin:first")
    manager.register(**args, prompt_text="first", argument_hint="<old>", prompt_sections={"old": "old"})
    manager.register(**args, shortcut="Ctrl+F")
    command = manager.get_command("run")
    assert (command.prompt_text, command.argument_hint, command.prompt_sections) == ("first", "<old>", {"old": "old"})
    manager.register("run", CommandType.PROMPT, source="plugin:second")
    command = manager.get_command("run")
    assert (command.prompt_text, command.argument_hint, command.prompt_sections) == ("", "", {})
