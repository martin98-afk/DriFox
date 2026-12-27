"""真实会话派发、插件注册表版本与打包路径。"""

import sys
from dataclasses import replace

import pytest

from drifox_zero import turns
from plugins.conversation_engine.core.conversation import events as ev
from plugins.conversation_engine.core.conversation.service import ConversationService
from plugins.extension_host.managers.plugin_manager import (
    _assert_writable_plugin_target,
    _resolve_system_plugin_dir,
    _standalone_ui,
)
from plugins.tool_runtime.toolkit.registry import ToolRegistry
from tools.eol_guard import write_text_keep_eol as write


def test_dispatch_pins_tools_between_turns_until_release():
    registry = ToolRegistry()
    assert registry.register("sample", {}, danger="safe", impl=lambda: 1, source="plugin:demo")
    history = []

    def dispatch(session, request):
        history.append((session, registry.get("sample").impl()))

    service = ConversationService(dispatcher=dispatch)
    service.send("first", "start")
    for number, name in ((2, "second"), (3, "third")):
        old = registry.snapshot()
        updated = replace(old["sample"], impl=lambda n=number: n)
        registry.replace_plugin_tools("demo", old, {"sample":updated}, None)
        service.send(name, "start")
        assert turns.current() is None
    for name in ("first", "second", "third"):
        service.publish(name, ev.RUN_FINISHED, {"ok": True})
        service.send(name, "again")
        service.publish(name, ev.RUN_FINISHED, {"ok": True})
    assert history == [("first",1),("second",2),("third",3)]*2
    registry.unregister_by_source("plugin:demo")
    assert service.session_version("first").run(registry.get, "sample") is None


def test_packaged_watch_root_and_read_only_guard_use_real_path(tmp_path,monkeypatch):
    resources = tmp_path / "Resources/plugins"
    resources.mkdir(parents=True)
    frameworks = tmp_path / "Frameworks"
    frameworks.mkdir()
    try:
        (frameworks/"plugins").symlink_to(resources, target_is_directory=True)
    except OSError:
        pytest.skip("无法创建目录链接")
    monkeypatch.setattr(sys,"_MEIPASS",str(frameworks),raising=False)
    assert _resolve_system_plugin_dir() == resources.resolve()
    with pytest.raises(PermissionError):
        _assert_writable_plugin_target(resources/"test")


def test_simple_windows_are_identified_without_import(tmp_path):
    entry = tmp_path/"ui/__init__.py"
    entry.parent.mkdir()
    source = 'raise RuntimeError()\ndef register_ui(r):\n    r.register_window("x","view",Window,title="Hello")\n'
    write(entry, source)
    assert _standalone_ui(tmp_path,"x") == {"windows":[{"id":"view","title":"Hello"}]}
    write(entry, source+'    r.register_message_factory("x","view",factory)\n')
    assert _standalone_ui(tmp_path,"x") is None
