"""补全卡移出输入区后仍跟随会话。完整拖放见 tests/ui/test_completion_sessions.py。"""

from types import SimpleNamespace

from PyQt5.QtWidgets import QWidget

from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry


def test_completion_session_bound_after_registration(qapp):
    reg = UIPluginRegistry()
    key = "session-draft"
    reg.register_floating_card("test-plugin", key, QWidget, "completion", title="草稿")
    assert reg.get_floating_cards()[key].session_bound
    window = SimpleNamespace(_window_id="window", _current_session_id="A")
    assert reg._completion_key(key, window) == key
