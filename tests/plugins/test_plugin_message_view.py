import pytest
from PyQt5.QtWidgets import QLabel

from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry
from plugins.qt_frontend.widgets.message_card import MessageCard
from plugins.qt_frontend.widgets.ui_helpers import render_batch_to_assistant_card


class Recorder(QLabel):
    def __init__(self, parent):
        super().__init__(parent)
        self.frames = []

    def render_message(self, snapshot):
        self.frames.append(snapshot)
        self.setText(" / ".join(b["type"] for b in snapshot["blocks"]))


@pytest.fixture
def make_card(qtbot, monkeypatch):
    registry = UIPluginRegistry()
    monkeypatch.setattr(UIPluginRegistry, "get_instance", lambda: registry)
    registry.register_ui_module("message_output_selection", lambda: "test-view", plugin_name="selector")

    def create(factory=Recorder):
        registry.register_output_mode("test-view", "视图", "", view_factory=factory, plugin_name="test")
        c = MessageCard(role="assistant")
        qtbot.addWidget(c)
        monkeypatch.setattr(c, "_is_effectively_visible", lambda: True)
        return c

    return create


def test_live_view(make_card, qtbot):
    card = make_card()
    card.start_streaming_anim()
    card.ensure_rendered()
    widget = card.viewer.findChild(Recorder)
    card.append_reasoning("检查")
    card.append_text("先读取")
    card.finish_output_phase("process")
    card.update_tool_streaming("id1", "read", {"path": "file.txt"})
    qtbot.waitUntil(lambda: any(b["type"] == "tool_streaming" for b in widget.frames[-1]["blocks"]))
    card.append_tool_result("read", {"path": "file.txt"}, "OK", True, tool_call_id="id1")
    card.append_text("结论")
    card.finish_output_phase("final")
    card.append_text("补充")
    card.finish_output_phase("stop_continuation")
    card.finish_streaming()
    frame = widget.frames[-1]
    assert not frame["streaming"] and not frame["history"]
    blocks = frame["blocks"]
    assert [(b["type"], b["phase"]) for b in blocks] == [
        ("reasoning", "process"), ("text", "process"), ("tool_result", "process"),
        ("text", "final"), ("text", "stop_continuation"),
    ]
    assert blocks[2]["tool_call_id"] == "id1" and blocks[2]["result"] == "OK"
    blocks[2]["arguments"]["path"] = "other.txt"
    assert card._content_data[2]["arguments"]["path"] == "file.txt"


def test_tool_started_before_mount(make_card):
    card = make_card()
    card.start_streaming_anim()
    card.update_tool_streaming("removed", "read", {"path": "a.txt"})
    card.remove_tool_streaming("removed")
    card.update_tool_streaming("active", "read", {"path": "b.txt"})
    card.ensure_rendered()
    frames = card.viewer.findChild(Recorder).frames
    assert [(b["type"], b["tool_call_id"]) for b in frames[-1]["blocks"]] == [("tool_streaming", "active")]
    card.append_tool_result("read", {"path": "b.txt"}, "OK", True, tool_call_id="active")
    assert [b["type"] for b in frames[-1]["blocks"]] == ["tool_result"]


def test_lazy_history(make_card):
    card = make_card()
    render_batch_to_assistant_card(card, [
        {"role": "assistant", "content": "旧消息"},
        {"role": "assistant", "content": "总结", "_output_phase": "final"},
        {"role": "assistant", "content": "核对完成", "_output_phase": "stop_continuation"},
    ])
    card.ensure_rendered()
    frame = card.viewer.findChild(Recorder).frames[-1]
    assert frame["version"] == 1 and frame["history"] and not frame["streaming"]
    assert [b["phase"] for b in frame["blocks"]] == ["unknown", "final", "stop_continuation"]


@pytest.mark.parametrize("invalid_factory", [True, False])
def test_faulty_view_keeps_native_text(make_card, invalid_factory):
    class Broken(QLabel):
        def render_message(self, snapshot):
            raise ValueError("render failed")

    card = make_card((lambda parent: object()) if invalid_factory else Broken)
    card.set_content("原文")
    card.ensure_rendered()
    assert card.viewer._plugin_widget is None
    assert card.viewer._widgets and "原文" in card.viewer._widgets[0].text()
