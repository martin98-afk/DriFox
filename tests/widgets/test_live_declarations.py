"""真实的 Qt 枚举、新辅助类和局部控件在同一批回滚。"""

import ast
import sys
import types

import pytest
from PyQt5.QtCore import QEvent, QObject
from PyQt5.QtWidgets import QLabel, QLineEdit, QWidget

from drifox_zero import distribution
from drifox_zero.loaders import live_source
from drifox_zero.loaders.live_source import Change, ReloadTransaction
from plugins.qt_frontend import live_ui
from plugins.qt_frontend.utils.render_cache import render_cache
from tools.eol_guard import write_text_keep_eol


@pytest.fixture
def local_module(tmp_path, monkeypatch):
    folder = tmp_path.resolve() / "plugins/qt_frontend"
    folder.mkdir(parents=True)
    file = folder / "live_probe.py"
    source = "def _label(x): return x + '!'\n"
    write_text_keep_eol(file, source)
    module = types.ModuleType("plugins.qt_frontend.live_probe")
    module.__file__ = str(file)
    module.QObject = QObject
    module.QEvent = QEvent
    module.render_cache = render_cache
    exec(compile(source, str(file), "exec"), vars(module))
    monkeypatch.setitem(sys.modules, module.__name__, module)
    options = distribution.bundled()["qt_frontend"]["system_services"].copy()
    options.pop("refresh", None)
    info = {"system_services": options, "reload_paths": {"live_probe.py": ["services"]}}
    monkeypatch.setattr(live_source, "trusted_path", lambda directory: directory == folder)
    monkeypatch.setattr(live_source, "bundled", lambda: {"qt_frontend": info})
    for key in ("_sources", "_prepared", "_receipts", "_retry"):
        monkeypatch.setattr(live_source, key, {})
    live_source.track("qt_frontend", folder)

    def publish(text):
        write_text_keep_eol(file, text)
        live_source.prepare_changes("qt_frontend", folder, [file])
        assert live_source.refresh("qt_frontend", folder, [file])
        assert live_source.reload_status("qt_frontend")["prepared"] == 1

    return module, source, publish


def test_new_qobject_uses_manifest_enum_and_existing_instances_update(local_module, qapp):
    module, source, publish = local_module
    declaration = """
class HistorySpanRanges(QObject):
    _CHANGES = frozenset((QEvent.Type.Move, QEvent.Type.Hide))
    def watches(self, event): return event in self._CHANGES
"""
    publish(source + declaration)
    watcher = module.HistorySpanRanges()
    assert watcher.watches(QEvent.Type.Move)
    publish(source + declaration.replace("Move", "Resize"))
    assert not watcher.watches(QEvent.Type.Move) and watcher.watches(QEvent.Type.Resize)
    with pytest.raises(ValueError):
        publish(source + declaration.replace("Move", "__name__"))
    assert watcher.watches(QEvent.Type.Resize)
    publish(source)
    assert not hasattr(module, "HistorySpanRanges")


def test_render_cache_is_authorized_by_identity(local_module):
    module, source, publish = local_module
    original = module._label
    cached = "@render_cache(maxsize=1, max_bytes=512 * 1024)\n" + source.replace("!", "?")
    module.render_cache = lambda **kwargs: pytest.fail("不能执行被替换的缓存工厂")
    with pytest.raises(ValueError):
        publish(cached)
    assert original("a") == "a!"
    module.render_cache = render_cache
    publish(cached)
    assert module._label("a") == original("a") == "a?"
    assert module._label.cache_info().currsize == 1
    published = module._label
    publish(cached.replace("?", "+"))
    assert published("a") == "a+"
    publish(source)
    assert module._label is original
    assert published("a") == original("a") == "a!"


def test_module_helper_does_not_visit_widgets_or_remount_customization(qapp, monkeypatch):
    def unexpected(*args):
        pytest.fail("纯辅助函数修改不应重建界面")

    monkeypatch.setattr(live_ui, "_matching_widgets", unexpected)
    monkeypatch.setattr(live_ui, "suspend_customization", unexpected)
    module = types.ModuleType("plugins.qt_frontend.widgets.example")
    helper = ast.parse("def helper(): return 1").body[0]
    with ReloadTransaction() as undo:
        live_ui.refresh([Change(module, module, "helper", None, helper)], undo)
        undo.commit()


def test_local_caption_preserves_live_content_and_rolls_back(qtbot):
    class Window(QWidget):
        pass

    windows = [Window() for _ in range(3)]
    for window in windows:
        qtbot.addWidget(window)
    titles = [QLabel("旧标题", window) for window in windows]
    titles[1].setText("运行中的结果")
    extra = QLabel("旧标题", windows[2])
    draft = QLineEdit(windows[0])
    draft.insert("输入中")

    def builder(text):
        return ast.parse(f"def setup_ui(self): label = QLabel({text!r}, self)").body[0]

    change = Change(sys.modules[__name__], Window, "setup_ui", builder("旧标题"), builder("新标题"))
    with ReloadTransaction() as undo:
        live_ui.refresh([change], undo)
        assert [title.text() for title in titles] == ["新标题", "运行中的结果", "旧标题"]
        assert extra.text() == "旧标题"
    assert titles[0].text() == "旧标题"
    assert draft.text() == "输入中" and draft.isUndoAvailable()


def test_local_buttons_can_swap_titles_without_swapping_callbacks(qtbot):
    from PyQt5.QtWidgets import QPushButton

    class Window(QWidget):
        pass

    window = Window()
    qtbot.addWidget(window)
    left, right = QPushButton("A", window), QPushButton("B", window)
    clicks = []
    left.clicked.connect(lambda: clicks.append("left"))
    right.clicked.connect(lambda: clicks.append("right"))

    def builder(a, b):
        return ast.parse(
            f"def setup_ui(self):\n    a = QPushButton({a!r}, self)\n    b = QPushButton({b!r}, self)"
        ).body[0]

    change = Change(sys.modules[__name__], Window, "setup_ui", builder("A", "B"), builder("B", "A"))
    with ReloadTransaction() as undo:
        live_ui.refresh([change], undo)
        assert (left.text(), right.text()) == ("B", "A")
        left.click()
        right.click()
        assert clicks == ["left", "right"]
    assert (left.text(), right.text()) == ("A", "B")


def test_updated_render_helpers_invalidate_cached_output_even_on_rollback(qapp, monkeypatch):
    core = types.ModuleType("plugins.qt_frontend.widgets.card_render_core")
    helpers = types.ModuleType("plugins.qt_frontend.widgets.render_helpers")
    monkeypatch.setitem(sys.modules, core.__name__, core)
    cached = {"draft": "旧 HTML"}
    core.clear_global_render_cache = cached.clear
    change = Change(helpers, helpers, "render_tool_block", None, None)
    with ReloadTransaction() as undo:
        live_ui.refresh([change], undo)
        assert not cached
        cached["draft"] = "回滚前的候选 HTML"
    assert not cached
