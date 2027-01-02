"""插件命令热更新、共享窗口快捷键和会话用量补算。耗时仅作同机比较。"""

from statistics import median
from time import perf_counter
from types import SimpleNamespace

import pytest

from tools.eol_guard import write_text_keep_eol

pytestmark = pytest.mark.perf


def _measure(label, action, *, settle=lambda: None, rounds=9):
    result = action()
    settle()
    samples = []
    for _ in range(rounds):
        start = perf_counter()
        result = action()
        samples.append((perf_counter() - start) * 1000)
        settle()
    print(f"{label} median_ms={median(samples):.3f}")
    return result


def test_plugin_command_edit(tmp_path, monkeypatch):
    from plugins.session_backend.core.commands import builtin_commands as commands
    from plugins.session_backend.core.commands.command_manager import CommandManager
    from plugins.extension_host.managers.plugin_manager import PluginManager

    manager = CommandManager()
    monkeypatch.setattr(CommandManager, "_instance", manager)
    monkeypatch.setattr(PluginManager, "is_initialized", lambda self: True)
    monkeypatch.setattr(PluginManager, "get_command_files_for_plugin", lambda self, owner: files)
    monkeypatch.setattr(commands, "_rebind_command_shortcuts", lambda: None)
    files = [tmp_path / f"command-{i}.md" for i in range(80)]

    def update(index, revision):
        write_text_keep_eol(
            files[index],
            f"---\ndescription: 命令 {index} 版本 {revision}\ntype: prompt\n"
            "parameters:\n  --mode: 运行模式\n  --fast: 快速\n"
            "prompt_sections:\n  --fast: 快速模式\n---\n" + f"正文 {revision}",
        )

    for i in range(len(files)):
        update(i, 0)
    versions = iter(range(10))

    def edit_one():
        revision = next(versions)
        update(0, revision)
        assert commands.reload_plugin_commands("sample") == len(files)
        changed = manager.get_command("command-0")
        assert changed is not None and changed.description == f"命令 0 版本 {revision}"
        assert changed.prompt_text == f"正文 {revision}"

    _measure("edit one of 80 commands", edit_one)


def test_shared_window_replay(qapp, qtbot, monkeypatch):
    from PyQt5.QtCore import QCoreApplication, QEvent
    from PyQt5.QtWidgets import QMainWindow, QShortcut, QWidget

    from plugins.session_backend.core.commands import command_manager
    from plugins.qt_frontend import dependencies, session_events, tray_manager, ui_plugin_registry, window_registry
    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

    manager = command_manager.CommandManager()
    keys = {f"command-{i}": f"Ctrl+Alt+F{i + 1}" for i in range(12)}
    ui = ui_plugin_registry.UIPluginRegistry()
    calls = []
    top = QMainWindow()
    qtbot.addWidget(top)

    class Tab(QWidget):
        _is_destroyed = False
        _clear_command_shortcuts = OpenAIChatToolWindow._clear_command_shortcuts

        def _register_command_shortcuts(self, force=False):
            calls.append(1)
            OpenAIChatToolWindow._register_command_shortcuts(self, force=force)

    tabs = [Tab(top) for _ in range(6)]
    notifications = []

    def notify():
        notifications.append(1)
        session_events._rebind_command_shortcuts({})

    handlers = SimpleNamespace(register=lambda *args: None, _handlers={})
    from plugins.session_backend.core.commands import builtin_commands

    builtin = SimpleNamespace(FunctionCommandHandlers=handlers, rebind_command_shortcuts=notify,
                              bind_ui_command=builtin_commands.bind_ui_command,
                              unbind_ui_command=builtin_commands.unbind_ui_command)
    monkeypatch.setattr(dependencies, "builtin_commands", builtin)
    monkeypatch.setattr(command_manager.CommandManager, "_instance", manager)
    monkeypatch.setattr(dependencies, "command_parser", command_manager)
    monkeypatch.setattr(
        tray_manager.TrayManager, "get_instance", lambda: SimpleNamespace(_setup_global_hotkey=lambda: None)
    )
    monkeypatch.setattr(ui_plugin_registry, "load_ui_command_shortcuts", lambda: keys)
    monkeypatch.setattr(window_registry, "alive_window_instances", lambda: tabs)
    monkeypatch.setattr(OpenAIChatToolWindow, "_window_shortcut_cache", {})
    ui._ui_commands = {name: (name, lambda args: None, "sample", True) for name in keys}

    def replay():
        calls.clear()
        notifications.clear()
        manager._commands.clear()
        ui.re_register_all_commands()
        assert len(notifications) == len(keys)
        return len(calls)

    def settle():
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        assert sorted(s.key().toString() for s in top.findChildren(QShortcut) if s.isEnabled()) == sorted(keys.values())

    count = _measure("12 shortcuts on six tabs", replay, settle=settle, rounds=5)
    print(f"Qt registrations per replay={count}")
    assert count == 1
    calls.clear()
    notifications.clear()
    ui.unregister_ui_commands("sample")
    assert len(notifications) == len(keys) and len(calls) == 1
    assert not any(shortcut.isEnabled() for shortcut in top.findChildren(QShortcut))


def test_usage_aggregation():
    from plugins.storage_backend.utils import token_usage_stats as stats

    messages = [
        {
            "role": "assistant",
            "model_name": f"model-{i % 3}",
            "timestamp": f"2026-12-2{i % 3} 12:00:00",
            "token_usage": {"input": 300 + i, "output": i, "cache_read": 20, "input_includes_cache": True},
        }
        for i in range(6000)
    ]
    totals = _measure("aggregate 6000 messages", lambda: stats._contribution(messages))
    for offset in range(3):
        day = f"2026-12-2{offset}"
        out = sum(range(offset, len(messages), 3))
        inp = out + 300 * 2000
        assert totals["days"][day] == [inp, out]
        assert totals["models"][day] == {f"model-{offset}": [inp, out]}
        assert totals["cache"][day] == [40000, 0, inp - 40000, 0]


def test_command_catalog(qapp, qtbot, monkeypatch):
    from PyQt5.QtWidgets import QVBoxLayout, QWidget

    from plugins.session_backend.core.commands.command_manager import CommandManager, CommandType
    from plugins.qt_frontend.widgets.cards.floating import command_card as cards

    manager = CommandManager()
    count = 1800
    skills = [{"name": f"entry-{i}", "description": "查询历史"} for i in range(count)]
    names = {f"entry-{i}" for i in range(60)}
    for kind in (CommandType.FUNCTION, CommandType.PROMPT, CommandType.AGENT):
        for i in range(count):
            manager.register(f"entry-{i}", kind, description="查询历史")
    monkeypatch.setattr(CommandManager, "_instance", manager)
    from plugins.extension_host.services import skill_catalog

    monkeypatch.setattr(skill_catalog, "base_resources", SimpleNamespace(get_local_skills=lambda **kw: skills))
    monkeypatch.setattr(cards, "get_pinned_keys", set)
    registry = SimpleNamespace(get_ui_commands_version=lambda: 1, get_ui_command_names=lambda: names)
    monkeypatch.setattr(cards, "UIPluginRegistry", SimpleNamespace(get_instance=lambda: registry))
    host = QWidget()
    qtbot.addWidget(host)
    host.resize(740, 520)
    card = cards.CommandCard()
    QVBoxLayout(host).addWidget(card)
    host.show()
    card.show()

    def rebuild():
        card._cache_dirty = True
        card._refresh_data()
        assert len(card._all_items) == 4 * count
        return card._search_catalog()

    _measure("build 7200 commands and skills", rebuild)
    assert {item["display_name"] for item in card._all_items if item["name"] == "entry-0"} == {
        "entry-0-cmd",
        "entry-0-agent",
        "entry-0-skill",
        "entry-0-prompt",
    }

    def render():
        for query, n in (("#ui", len(names)), ("#skill 历史", count), ("type:agent|type:prompt", 2 * count)):
            card.load_items(query, incremental=True)
            assert len(card._filtered_items) == n
            assert not card.grab().isNull()

    _measure("three filters with offscreen rendering", render, settle=qapp.processEvents)
    card.dismiss()
