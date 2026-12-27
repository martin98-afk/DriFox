"""首次设置：模型接入独立于可选项；配置变化与重启选择反映真实状态。"""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PyQt5.QtCore import QObject, pyqtSignal
from PyQt5.QtTest import QSignalSpy
from plugins.qt_frontend.qt import PushButton

from plugins.qt_frontend.widgets import first_run_guide as onboarding


class _Item(QObject):
    valueChanged = pyqtSignal(object)

    def __init__(self, value):
        super().__init__()
        self.value = value

    def change(self, value):
        self.value = value
        self.valueChanged.emit(value)


@pytest.fixture
def guide(qtbot, monkeypatch):
    cfg = SimpleNamespace(secret_mode=_Item("none"), personal_cloud_connected=_Item(False))
    # 仅替代引导页读取的配置，保留全局主题与字体所用的 Settings。
    monkeypatch.setattr(onboarding, "base_settings", lambda: cfg)
    widget = onboarding.FirstRunGuide()
    qtbot.addWidget(widget)
    return widget


def test_model_actions_and_skip(guide):
    add, choose, done = (QSignalSpy(signal) for signal in (guide.addProvider, guide.chooseModel, guide.finished))
    guide.primary.click()
    assert len(add) == 1
    guide.skip.click()
    assert len(done) == 1
    guide.update_progress(True, "")
    guide.primary.click()
    assert len(choose) == 1
    guide.update_progress(True, "test-model")
    assert "test-model" in guide.model_status.text()
    guide.primary.click()
    assert len(done) == 2


def test_preferences_follow_changes(guide, monkeypatch):
    assert "明文" in guide.key_status.text()
    guide.cfg.secret_mode.change("password")
    assert "密码加密" in guide.key_status.text()
    opened = QSignalSpy(guide.openAccount)
    assert "Gitee" in guide.account_status.text()
    guide.account_button.click()
    assert len(opened) == 1
    guide.cfg.personal_cloud_connected.change(True)
    assert "已连接" in guide.account_status.text()
    assert guide.account_button.text() == "管理同步"
    guide.cfg.personal_cloud_connected.change(False)
    assert guide.account_button.text() == "配置同步"


@pytest.mark.parametrize("safe", [False, True])
def test_switch_mode_requires_explicit_restart(guide, monkeypatch, safe):
    from plugins.qt_frontend.utils import app_restart
    from plugins.qt_frontend.widgets.common_dialogs import ConfirmDialog

    monkeypatch.setattr("plugins.foundation.utils.safe_mode.is_safe_mode", lambda: safe)
    restart = Mock(return_value=True)
    monkeypatch.setattr(app_restart, "restart_application", restart)
    button = next(b for b in guide.findChildren(PushButton) if b.accessibleName().startswith("插件启动模式"))
    monkeypatch.setattr(ConfirmDialog, "exec_", lambda dialog: dialog.close())
    button.click()
    restart.assert_not_called()
    monkeypatch.setattr(ConfirmDialog, "exec_", lambda dialog: dialog.confirmed.emit())
    button.click()
    restart.assert_called_once_with(**{("drop_args" if safe else "extra_args"): [onboarding.safe_mode.SAFE_MODE_FLAG]})


def test_setup_actions_stay_together_on_narrow_window(guide, qtbot):
    guide.resize(420, 560)
    guide.show()
    qtbot.waitUntil(guide.skip.isVisible)
    assert guide.primary.parentWidget() is guide.skip.parentWidget()
    assert guide.findChildren(onboarding.TransparentPushButton) == [guide.skip]
    assert guide.primary.geometry().right() < guide.skip.geometry().left()
    assert guide.skip.visibleRegion().boundingRect().width() == guide.skip.width()
    guide.update_progress(True, "聊天模型")
    assert guide.skip.isHidden() and guide.primary.text() == "开始对话"
