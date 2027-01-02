"""完整窗口加载汇报规则并从会话记录恢复图片、视频和成果栏。"""

import json
from pathlib import Path

import pytest
from plugins.session_backend.services.clients import by_scope

from tests.ui.test_history_first_paint import _reset_to_empty_session, _seed_history


@pytest.mark.ui
def test_visual_delivery(ui_app, qtbot, ui_capture, tmp_path, request):
    from plugins.extension_host.managers.plugin_manager import PluginManager
    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry
    from plugins.tool_backend.toolkit.registry import ToolRegistry

    mw, tm = ui_app["chat_window"], ui_app["tm"]
    qtbot.waitUntil(lambda: not mw._initialization_in_progress, timeout=30000)
    original_size = tm.size()
    request.addfinalizer(lambda: tm.resize(original_size))
    tm.resize(1080, 900)
    _reset_to_empty_session(mw)
    # 离屏窗口不启动插件扫描和监听，只按真实清单加载本用例用到的组件。
    pm = PluginManager()
    plugin = pm._discover_and_register("artifacts-manager")
    assert plugin is not None
    by_scope(mw._window_id).backend.agent_manager._load_one_plugin_hooks(pm, plugin)
    request.addfinalizer(lambda: by_scope(mw._window_id).backend.agent_manager.cleanup_plugin_artifacts(plugin.name))
    prompt = by_scope(mw._window_id).backend.agent_manager.get_agent_system_prompt("build")
    assert prompt.count("<visual_delivery>") == 1
    registry = UIPluginRegistry.get_instance()
    assert registry.load_plugin(plugin.name, plugin.path)
    request.addfinalizer(lambda: registry.unload_plugin(plugin.name))
    root = Path(__file__).parents[2]
    picture = root / "images/readme/tasks-light.webp"
    video = tmp_path / "视频示例 #1.mp4"
    video.write_bytes((root / "tests/fixtures/webview-h264.mp4").read_bytes())
    args = {
        "items": [{"path": str(picture), "description": "任务看板"}, {"path": str(video), "description": "视频示例"}]
    }
    show = ToolRegistry.get_instance().get("show_artifacts")
    assert show is not None and show.impl is not None
    result = show.impl({"workdir": str(tmp_path)}, **args)
    assert result.success
    call = {"id": "show", "type": "function", "function": {"name": "show_artifacts", "arguments": json.dumps(args)}}
    messages = [
        {"role": "user", "content": "帮我看一下任务进度，附上看板和视频示例。"},
        {"role": "assistant", "content": "", "tool_calls": [call]},
        {"role": "tool", "tool_call_id": "show", "name": "show_artifacts", "arguments": args, **result.to_dict()},
        {
            "role": "assistant",
            "content": (
                "5 项任务已完成 2 项。**跨相册与空状态测试**进度为 70%，筛选状态审查为 45%。\n\n"
                f"![任务看板]({picture.as_posix()})\n\n[播放视频示例](<{video.as_posix()}>)"
            ),
            "_output_phase": "final",
        },
    ]
    mw._switch_to_session_by_id(_seed_history(mw, messages, "任务进度与演示"))
    qtbot.waitUntil(lambda: bool(len(mw._batch_cards) > 1 and mw._batch_cards[1]))
    card = mw._batch_cards[1][0]
    qtbot.waitUntil(lambda: bool(card.viewer and card.is_layout_height_settled()))
    panel = card.get_inline_panel("artifacts")
    assert card.get_inline_panel("artifact-progress") is None
    assert panel is not None
    assert [(item["kind"], item["path"]) for item in panel._items] == [("image", str(picture)), ("video", str(video))]
    qtbot.waitUntil(lambda: card.viewer.height() > 200 and panel.isVisible(), timeout=10000)
    ui_capture(mw, "visual-report")
    ui_capture(tm, "visual-report-full")


@pytest.mark.ui
def test_streaming_artifacts_and_explicit_markdown(ui_app, qtbot, ui_capture, monkeypatch, request):
    from plugins.extension_host.managers.plugin_manager import PluginManager
    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry
    from plugins.tool_backend.toolkit.result import ToolResult

    mw = ui_app["chat_window"]
    qtbot.waitUntil(lambda: not mw._initialization_in_progress, timeout=30000)
    _reset_to_empty_session(mw)
    plugin = PluginManager()._discover_and_register("artifacts-manager")
    assert plugin is not None
    registry = UIPluginRegistry.get_instance()
    assert registry.load_plugin(plugin.name, plugin.path)
    request.addfinalizer(lambda: registry.unload_plugin(plugin.name))
    card = mw._append_assistant_message()
    card.start_streaming_anim()
    monkeypatch.setattr(mw, "_current_assistant_card", card)
    monkeypatch.setattr(mw, "_is_streaming", True)
    image = str(Path(__file__).parents[2] / "images/readme/tasks-light.webp")
    result = ToolResult(True, content=f"已生成预览\n![预览]({image})", artifacts=[{"path": image}])
    mw._on_tool_result_received("first-preview", "capture_preview", {"path": "index.html"}, result)
    assert card.get_inline_panel("artifact-progress") is None
    panel = card.get_inline_panel("artifacts")
    assert panel is not None
    qtbot.waitUntil(panel.isVisible, timeout=10000)
    mw._on_tool_result_received("second-preview", "show_artifacts", {}, result.to_dict())
    assert card.get_inline_panel("artifact-progress") is None
    assert [item["path"] for item in panel._items] == [image]
    assert not any(b.get("type") == "text" and image in b.get("text", "") for b in card._content_data)
    ui_capture(mw, "streaming-artifacts")

    markdown = f"![任务看板]({image})"
    card.append_text(markdown, output_phase="final")
    card.finish_streaming()
    assert [b["text"] for b in card._content_data if b.get("type") == "text" and image in b["text"]] == [markdown]
    assert card.get_inline_panel("artifacts") is panel
    assert registry.get_card_inline_panel("artifact-progress") is None
    ui_capture(mw, "markdown-and-artifacts")
