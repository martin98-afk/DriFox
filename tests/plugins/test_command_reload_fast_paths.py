"""插件命令复用 YAML 解析结果，快捷键在同步批次结束前重建。"""

from types import SimpleNamespace

import pytest

from tools.eol_guard import write_text_keep_eol


def test_frontmatter_isolated_with_live_body_and_permissions(tmp_path, monkeypatch):
    from plugins.conversation_engine.core.commands import builtin_commands as commands
    from plugins.conversation_engine.core.commands.command_manager import CommandManager

    path = tmp_path / "demo.md"
    header = (
        "---\ndescription: 甲\nparameters:\n  - name: --kind=\n    enum: [a, b]\n"
        "prompt_sections:\n  common: 提示\n---\n"
    )
    parse = commands.yaml.safe_load
    reads = []
    monkeypatch.setattr(commands.yaml, "safe_load", lambda text: reads.append(text) or parse(text))
    current = ["限制 A"]
    monkeypatch.setattr(commands, "_generate_tool_restriction_text", lambda meta: current[0])
    commands._parse_frontmatter.cache_clear()
    try:
        write_text_keep_eol(path, header + "正文 A")
        first = commands._load_command_file(path)
        assert first is not None
        assert first["prompt_text"] == "限制 A正文 A"
        first["prompt_sections"]["common"] = "外部修改"
        first["parameters"][0].value_options.clear()
        current[0] = "限制 B"
        write_text_keep_eol(path, header + "正文 B")
        second = commands._load_command_file(path)
        assert second is not None
        assert second["prompt_sections"] == {"common": "提示"}
        assert second["parameters"][0].value_options == ["a", "b"]
        assert second["prompt_text"] == "限制 B正文 B"
        agent = commands._register_one_agent_command(CommandManager(), path)
        assert agent is not None and agent["description"] == "甲"
        assert len(reads) == 1
        write_text_keep_eol(path, header.replace("甲", "乙") + "正文 C")
        changed = commands._load_command_file(path)
        assert changed is not None and changed["description"] == "乙"
        assert len(reads) == 2
        write_text_keep_eol(path, "---\ndescription: [\n---\n错误")
        assert commands._load_command_file(path) is None
        write_text_keep_eol(path, header + "修复")
        fixed = commands._load_command_file(path)
        assert fixed is not None and fixed["prompt_text"] == "限制 B修复"
    finally:
        commands._parse_frontmatter.cache_clear()


def test_shortcuts_rebuild_once_per_window_even_on_partial_failure(qapp, monkeypatch):
    from plugins.qt_frontend import session_events, tray_manager, window_registry
    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

    calls = []
    a, b = object(), object()

    def tab(parent, *, broken=False, closed=False):
        def register(force):
            assert force
            if broken:
                raise RuntimeError("该标签已销毁")
            calls.append(parent)

        return SimpleNamespace(_is_destroyed=closed, window=lambda: parent, _register_command_shortcuts=register)

    tabs = [tab(a, broken=True), tab(a), tab(b), tab(a), tab(b), tab(object(), closed=True)]
    monkeypatch.setattr(window_registry, "alive_window_instances", lambda: tabs)
    monkeypatch.setattr(OpenAIChatToolWindow, "_destroy_all_command_shortcuts", lambda: calls.append("clear"))
    tray = SimpleNamespace(_setup_global_hotkey=lambda: calls.append("tray"))
    monkeypatch.setattr(tray_manager.TrayManager, "get_instance", lambda: tray)
    with session_events.batch_command_shortcuts():
        pass
    assert calls == []
    with pytest.raises(ValueError), session_events.batch_command_shortcuts():
        session_events._rebind_command_shortcuts({})
        with session_events.batch_command_shortcuts():
            session_events._rebind_command_shortcuts({})
        assert calls == []
        raise ValueError("中断本次重载")
    assert calls == ["clear", a, b, "tray"]
    calls.clear()
    session_events._rebind_command_shortcuts({})
    assert calls == ["clear", a, b, "tray"]
