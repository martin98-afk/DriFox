"""测量会话过渡、模型切换、长标题排版。每项独立运行，时间仅用于同机比较。"""

from statistics import median
from time import perf_counter

import pytest
from PyQt5.QtCore import QCoreApplication, QEvent, QEventLoop, QTimer, QVariantAnimation
from PyQt5.QtWidgets import QWidget

from plugins.qt_frontend.utils.motion import Animations
from plugins.qt_frontend.widgets.history_first_paint import HistoryFirstPaintGate, capture_chat_frame
from plugins.qt_frontend.widgets.servo_view import servo_host_path

pytestmark = pytest.mark.perf
requires_servo = pytest.mark.skipif(servo_host_path() is None, reason="需要本地 Servo 宿主")


def _evaluate(view, script):
    # 直接等回调返回，避免 qtbot.waitUntil 的轮询步长覆盖短操作的耗时。
    values = []
    loop = QEventLoop()
    timeout = QTimer(loop)
    timeout.setSingleShot(True)
    timeout.timeout.connect(loop.quit)

    def done(value):
        values.append(value)
        loop.quit()

    view.runJavaScript(script, done)
    if not values:
        timeout.start(5000)
        loop.exec_()
    assert values, "等待本地页面超时"
    return values[0]


def test_crossfade_cost(qapp, qtbot, monkeypatch):
    """以 QT_SCALE_FACTOR=2 启动 pytest 可测量高分屏。"""
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    viewport = QWidget()
    qtbot.addWidget(viewport)
    viewport.resize(1250, 720)
    content = QWidget(viewport)
    content.setGeometry(viewport.rect())
    content.setStyleSheet("background:#e8c092")
    viewport.show()
    qapp.processEvents()
    frame = capture_chat_frame(viewport)
    if frame is None:
        pytest.skip("当前配置或像素上限不支持视口交叉淡化")
    content.setStyleSheet("background:#496387")
    gate = HistoryFirstPaintGate(lambda: viewport, lambda: None, lambda *_: None)
    samples = []
    for _ in range(18):
        gate.begin("session", frame)
        gate._cover._frame_anim.setCurrentTime(130)
        qapp.processEvents()
        start = perf_counter()
        assert gate.reveal(animate=True)
        fade = gate._fading.findChildren(QVariantAnimation)[-1]
        fade.pause()
        for i in range(1, 9):
            fade.setCurrentTime(i * fade.duration() // 9)
            qapp.processEvents()
        samples.append((perf_counter() - start) * 1000)
        gate.cancel()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
    print(f"视口 {viewport.devicePixelRatioF():g}x，淡出八帧中位 {median(samples[2:]):.2f} ms")


@requires_servo
def test_picker_selection_cost(qtbot):
    from plugins.qt_frontend.widgets.cards.settings.model_selector_card import ModelSelectorCardContent

    picker = ModelSelectorCardContent()
    qtbot.addWidget(picker)
    picker.resize(675, 460)
    rows = [(p, [f"model-{i:03d}" for i in range(100)], True) for p in "ABCDEF"]
    picker.show()
    qtbot.waitUntil(lambda: picker._ready, timeout=10000)
    samples = []
    try:
        for i in range(5):
            picker.set_providers_data(rows, "D", f"model-{i:03d}")
            start = perf_counter()
            assert _evaluate(picker._view, "visible.length") == 600
            samples.append((perf_counter() - start) * 1000)
        assert _evaluate(picker._view, "selected.model.name") == "model-004"
        print(f"选模脚本往返首次 {samples[0]:.2f} ms，切换选中项中位 {median(samples[1:]):.2f} ms")
    finally:
        picker.hide()
        picker._release()


@requires_servo
def test_label_layout_cost(qtbot):
    from plugins.qt_frontend.widgets.cards.settings.web_settings_page import SettingsWebPage

    row = {"type": "models", "key": "models", "items": [{"name": "initial", "enabled": True}]}
    page = SettingsWebPage({"sections": [{"rows": [row]}]}, values_provider=dict, writers={})
    qtbot.addWidget(page)
    page.resize(675, 460)
    page.show()
    qtbot.waitUntil(lambda: bool(page._view and page._committed_height), timeout=10000)
    try:
        result = _evaluate(
            page._view,
            """(() => {
                const root = document.getElementById('root');
                window.__setModels(Array.from({length:80}, (_,i)=>({
                    name:'test-long-'+i+'-model-'+'abcdefghij'.repeat(4)+'-keyword', enabled:true
                })));
                const measure = force => Array.from({length:4}, ()=>{
                    const start = performance.now();
                    fitAll(root,force);
                    void root.offsetHeight;
                    return performance.now()-start;
                });
                return [measure(true),measure(false),root.querySelectorAll('.model-name').length];
            })()""",
        )
        forced, cached, count = result
        assert count == 80
        print(f"80 行重测中位 {median(forced):.2f} ms，重复通知中位 {median(cached):.2f} ms")
    finally:
        page.hide()
        page._view.shutdownRenderer()
