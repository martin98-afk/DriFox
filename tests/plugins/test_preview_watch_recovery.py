"""预览文件事件丢失时，以实际写入和 Qt 定时器验证恢复，不依赖平台事件顺序。"""

from importlib import import_module
from types import SimpleNamespace
from unittest.mock import Mock

from PyQt5.QtWidgets import QWidget

from tools.eol_guard import write_text_keep_eol as write


def test_recover_silent_edit_once_then_stop_verifying_when_hidden(qtbot, tmp_path):
    panel = QWidget()
    qtbot.addWidget(panel)
    panel.show()
    source = tmp_path / "example/ui/page.py"
    source.parent.mkdir(parents=True)
    write(source, "title = 1")
    session = SimpleNamespace(work=tmp_path.resolve(), installed=False, matches_work=Mock(return_value=False))
    panel.track = SimpleNamespace(session=session, entry="page")
    panel.hub = Mock()
    panel.load = Mock()
    watch = import_module("plugins.plugin-hub.ui.preview")._PreviewWatch(panel)
    watch.fallback.setInterval(30)
    watch.delay.setInterval(20)
    try:
        assert watch.sync()
        watch.files.blockSignals(True)
        temp = source.with_suffix(".tmp")
        write(temp, "title = 2")
        temp.replace(source)
        qtbot.waitUntil(lambda: panel.load.call_count == 1, timeout=1000)
        write(source, "title = 3")
        qtbot.waitUntil(lambda: panel.load.call_count == 2, timeout=1000)
        qtbot.wait(100)
        assert panel.load.call_count == 2 and session.matches_work.call_count == 2
        panel.hide()
        assert not watch.sync()
        assert not watch.fallback.isActive() and not watch.files.files()
    finally:
        watch.stop()
