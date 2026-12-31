"""压缩通知在实际聊天卡片上的增量更新和折叠。"""

from pathlib import Path

import pytest


@pytest.fixture
def focus_mode(ui_app, monkeypatch):
    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry

    registry = UIPluginRegistry()
    name = "system-message-output"
    assert registry.load_plugin(name, Path(__file__).resolve().parents[2] / "plugins" / name)
    try:
        mode = registry.get_ui_module("message_output:focus-summary")
        monkeypatch.setattr("plugins.qt_frontend.contracts.message_layout.selected_mode", lambda: mode)
        yield mode
    finally:
        registry.unload_plugin(name)


@pytest.mark.ui
def test_context_activity_in_execution_group(ui_app, qtbot, ui_capture, monkeypatch, focus_mode):
    from tests.ui.test_history_first_paint import _reset_to_empty_session

    window = ui_app["chat_window"]
    _reset_to_empty_session(window)
    card = window._append_assistant_message()
    card.start_streaming_anim()
    monkeypatch.setattr(window, "_current_assistant_card", card)
    monkeypatch.setattr(window, "_is_streaming", True)
    # 空卡先显示占位，正文下一帧才挂载。首条事件允许先进入缓存，再检查真实 DOM。
    card.append_tool_result("read", {"path": "build.log"}, "E-913", True, tool_call_id="read-log")
    window._on_context_activity({"kind": "running", "model": "small:7b"})
    qtbot.waitUntil(lambda: bool(card.viewer and card.viewer._is_js_ready), timeout=10000)
    viewer = card.viewer
    js = viewer._run_js_sync

    def wait_for(expression):
        qtbot.waitUntil(lambda: bool(viewer._is_js_ready and js(expression)), timeout=10000)

    wait_for("document.querySelector('.dfx-group-items .dfx-context-activity')?.offsetHeight > 0")
    assert js("document.querySelector('.dfx-group-overview').textContent") == "执行过程 · 1 次操作"
    assert js("document.querySelector('.dfx-group-items').lastElementChild.dataset.blockKind") == "context_activity"
    label = "document.querySelector('.dfx-context-activity summary').textContent"
    assert "small:7b" in js(label)
    ui_capture(card, "context-running")
    window._on_context_activity({"kind": "running", "model": "backup-v2"})
    wait_for(f"{label}.includes('backup-v2')")
    assert "small:7b" not in js(label)
    window._on_context_activity(
        {
            "kind": "fallback",
            "before": 8200,
            "after": 2400,
            "messages": 12,
            "trigger": "tool_history",
            "reason": "output_limit",
        }
    )
    wait_for("document.querySelector('.dfx-context-activity')?.dataset.state === 'fallback'")
    assert js("document.querySelectorAll('.dfx-context-activity').length") == 1
    assert "backup-v2" not in js(label)
    assert "摘要达到输出上限" in js(label)
    assert "工具历史压缩线" in js("document.querySelector('.dfx-context-activity > div').textContent")
    js("document.querySelector('.dfx-context-activity summary').click()")
    wait_for("document.querySelector('.dfx-context-activity > div')?.offsetHeight > 0")
    ui_capture(card, "context-fallback")
    card.append_text("继续核对已有回执。", output_phase="final")
    card.finish_streaming()
    wait_for("document.querySelector('.dfx-group-body[data-group-hidden] .dfx-context-activity') != null")
    wait_for("document.body.innerText.includes('继续核对已有回执')")
    ui_capture(card, "context-folded")
