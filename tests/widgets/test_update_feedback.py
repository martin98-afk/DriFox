"""启动时检查更新不打断输入，手动检查仍有反馈。"""

from types import SimpleNamespace
from unittest.mock import Mock


def test_overlapping_update_feedback(qtbot, monkeypatch):
    from plugins.qt_frontend import update_checker as mod

    monkeypatch.setattr(mod.UpdateChecker, "_instance", None)
    parent = mod.QWidget()
    qtbot.addWidget(parent)
    checker = mod.UpdateChecker(parent)

    class Checker(mod.QWidget):
        check_finished = mod.pyqtSignal(object)
        error = mod.pyqtSignal(str)

        def start(self):
            pass

    monkeypatch.setattr(mod, "base_resources", SimpleNamespace(AsyncUpdateChecker=Checker))
    failed, latest = Mock(), Mock()
    monkeypatch.setattr(checker, "create_errorbar", failed)
    monkeypatch.setattr(mod.InfoBar, "success", latest)

    checker.check_update(silent=True)
    auto = checker.async_checker
    checker.check_update()
    manual = checker.async_checker
    release = {"tag_name": checker.current_version}
    auto.error.emit("限流")
    auto.check_finished.emit(release)
    failed.assert_not_called()
    latest.assert_not_called()
    manual.error.emit("限流")
    failed.assert_called_once_with("检查更新失败", "限流")
    manual.check_finished.emit(release)
    latest.assert_called_once()
    auto.check_finished.emit({"tag_name": "v9999.0.0"})
    assert checker.get_available_update()["version"] == "9999.0.0"
