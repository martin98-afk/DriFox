"""独立 Servo 视图退役时，延迟销毁不能干扰新页面的加载或回退。"""

from pathlib import Path

import pytest
from PyQt5 import sip
from PyQt5.QtCore import QCoreApplication, QEvent, QProcess
from PyQt5.QtWidgets import QWidget

from plugins.qt_frontend.widgets.servo_view import ServoView, servo_host_path


@pytest.mark.stress
@pytest.mark.parametrize("recover", [False, True], ids=["missing-host", "native-recovery"])
def test_failed_view_retirement_preserves_successor(qtbot, tmp_path, monkeypatch, recover):
    if recover and servo_host_path() is None:
        pytest.skip("恢复渲染需要 drifox-servo-host")
    owner = QWidget()
    qtbot.addWidget(owner)
    live = ServoView(owner)
    live_profile = Path(live._profile.path())
    errors = []
    live.renderFailed.connect(errors.append)
    with monkeypatch.context() as missing:
        missing.setenv("DRIFOX_SERVO_HOST", str(tmp_path / "absent"))
        with qtbot.waitSignal(live.loadFinished) as initial:
            live.setHtml("<title>initial</title>")
        assert initial.args == [False]
        assert len(errors) == 1 and "drifox-servo-host" in errors[0]

    for index in range(8):
        old = ServoView(owner, executable=tmp_path / "absent")
        profile = Path(old._profile.path())
        process = old._process
        with qtbot.waitSignal(old.renderFailed, timeout=5000):
            old.setHtml("<title>old</title>")
        assert process.state() == QProcess.NotRunning
        old.deleteLater()
        assert not sip.isdeleted(old)
        if recover:
            with qtbot.waitSignal(live.loadFinished, timeout=20000) as loaded:
                live.setHtml(f"<title>next-{index}</title>")
            assert loaded.args == [True]
            titles = []
            live.runJavaScript("document.title", titles.append)
            qtbot.waitUntil(lambda: bool(titles), timeout=5000)
            assert titles == [f"next-{index}"]
            assert len(errors) == 1
        else:
            with monkeypatch.context() as missing:
                missing.setenv("DRIFOX_SERVO_HOST", str(tmp_path / "absent"))
                with qtbot.waitSignal(live.loadFinished) as failed:
                    live.setHtml("<title>fallback</title>")
                assert failed.args == [False]
            assert len(errors) == index + 2
        if not sip.isdeleted(old):
            QCoreApplication.sendPostedEvents(old, QEvent.DeferredDelete)
        if not sip.isdeleted(process):
            QCoreApplication.sendPostedEvents(process, QEvent.DeferredDelete)
        assert sip.isdeleted(process) and not profile.exists()
        assert sip.isdeleted(old) and live_profile.is_dir()

    live.shutdownRenderer()
    live.shutdownRenderer()
    live.deleteLater()
    QCoreApplication.sendPostedEvents(live, QEvent.DeferredDelete)
    assert sip.isdeleted(live)
    qtbot.waitUntil(lambda: not live_profile.exists(), timeout=5000)
