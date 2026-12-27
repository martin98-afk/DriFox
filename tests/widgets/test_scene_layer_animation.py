# -*- coding: utf-8 -*-
"""SceneLayer 动画背景层测试

假 source 验证挂载、订阅与降级路径，局部重绘用真实 WebP 对照整帧绘制。
"""

import base64
import math
import time

import pytest
from PyQt5.QtCore import QSize
from PyQt5.QtGui import QColor, QImage, QPainter, QResizeEvent
from PyQt5.QtWidgets import QApplication, QWidget

class _FakeSource:
    def __init__(self, failed=False):
        self.failed = failed
        self.fps = 12
        self.current = None if failed else QImage(4, 4, QImage.Format_ARGB32)
        self.subs = []
        # O1 预缩放几何登记：生产 AnimationSource 的主线程接口同签名
        self.geometries = {}
        self.unregistered = []

    def changed_rect_since(self, previous):
        return None

    def register_geometry(self, key, geo):
        self.geometries[key] = geo

    def unregister_geometry(self, key):
        self.unregistered.append(key)
        self.geometries.pop(key, None)

    def subscribe(self, layer):
        if layer not in self.subs:
            self.subs.append(layer)

    def unsubscribe(self, layer):
        self.subs = [s for s in self.subs if s is not layer]

    def has_subscribers(self):
        return bool(self.subs)

class _FakeRegistry:
    def __init__(self, source):
        self.source = source

    def acquire(self, path, fps=12):
        return self.source

class _FakeClock:
    def __init__(self):
        self.tracked = []

    def track(self, source):
        self.tracked.append(source)

@pytest.fixture()
def harness(qapp, monkeypatch):
    from plugins.qt_frontend.widgets import scene_layer as sl

    source = _FakeSource()
    clock = _FakeClock()
    monkeypatch.setattr(sl.AnimationRegistry, "instance", classmethod(lambda cls: _FakeRegistry(source)))
    monkeypatch.setattr(sl.BackgroundClock, "instance", classmethod(lambda cls: clock))

    host = QWidget()
    host.resize(800, 600)
    layer = sl.SceneLayer(host)
    layer.setGeometry(host.rect())
    yield host, layer, source, clock
    layer.clear()
    host.deleteLater()

def _anim(src="bg/a.webp", **kw):
    cfg = {"src": src, "fps": 12}
    cfg.update(kw)
    return cfg

class TestAnimationMount:
    def test_animation_creates_view_and_subscribes(self, harness):
        _host, layer, source, clock = harness
        layer.apply_config({"animation": _anim()}, image_resolver=lambda p: p)
        assert layer._anim_view is not None
        assert source.subs == [layer]
        assert clock.tracked == [source]

    def test_frame_pushed_to_view(self, harness):
        _host, layer, source, _clock = harness
        layer.apply_config({"animation": _anim()}, image_resolver=lambda p: p)
        img = QImage(8, 8, QImage.Format_ARGB32)
        layer.on_animation_frame(img)
        assert layer._anim_view._frame is img

    def test_new_frame_without_prescale_replaces_previous_pixels(self, harness):
        _host, layer, _source, _clock = harness
        layer.apply_config({"animation": _anim()}, image_resolver=lambda p: p)
        view = layer._anim_view
        target = view.rect()
        first = QImage(8, 8, QImage.Format_ARGB32)
        first.fill(0xFFA02020)
        second = first.copy()
        second.fill(0xFF20A020)
        key = (8, 8, target.width(), target.height(), view._fit, view._position)
        layer.on_animation_frame(first, {key: first.scaled(target.size())})
        assert view._scaled_frame(target).pixel(0, 0) == first.pixel(0, 0)
        layer.on_animation_frame(second)
        assert view._scaled_frame(target).pixel(0, 0) == second.pixel(0, 0)

    def test_reapply_without_animation_unsubscribes(self, harness):
        _host, layer, source, _clock = harness
        layer.apply_config({"animation": _anim()}, image_resolver=lambda p: p)
        layer.apply_config({"color": "#123456"}, image_resolver=lambda p: p)
        assert layer._anim_view is None
        assert source.subs == []

    def test_clear_unsubscribes(self, harness):
        _host, layer, source, _clock = harness
        layer.apply_config({"animation": _anim()}, image_resolver=lambda p: p)
        layer.clear()
        assert source.subs == []

    def test_disabled_animation_ignored(self, harness):
        _host, layer, source, _clock = harness
        layer.apply_config(
            {"animation": _anim(enabled=False)}, image_resolver=lambda p: p
        )
        assert layer._anim_view is None
        assert source.subs == []

    def test_failed_source_degrades(self, qapp, monkeypatch):
        """素材解码失败时不建层，保留静态图/底色（降级链）"""
        from plugins.qt_frontend.widgets import scene_layer as sl

        bad = _FakeSource(failed=True)
        monkeypatch.setattr(sl.AnimationRegistry, "instance", classmethod(lambda cls: _FakeRegistry(bad)))
        monkeypatch.setattr(sl.BackgroundClock, "instance", classmethod(lambda cls: _FakeClock()))

        host = QWidget()
        layer = sl.SceneLayer(host)
        layer.apply_config({"animation": _anim()}, image_resolver=lambda p: p)
        assert layer._anim_view is None
        host.deleteLater()

class TestResizeSync:
    """窗口/侧栏 resize 同步链（动画层是绝对定位子控件，不参与布局）

    回归背景：_apply_region_animation 此前漏装 installEventFilter，
    webp 动画背景停在创建时的尺寸，窗口拉大后露底。
    """

    def test_parent_resize_via_event_filter(self, harness):
        """宿主装 filter 后 resize，层与动画视图几何跟随"""
        host, layer, source, _clock = harness
        layer.apply_config({"animation": _anim()}, image_resolver=lambda p: p)
        host.installEventFilter(layer)
        host.resize(1000, 750)
        # 未 show 的顶层 widget resize() 只改尺寸不派发 Resize 事件（原生
        # 句柄未创建），真实窗口已 show 必然派发；此处补同步派发走真实
        # eventFilter 链
        QApplication.sendEvent(host, QResizeEvent(QSize(1000, 750), QSize(800, 600)))
        assert (layer.width(), layer.height()) == (1000, 750)
        assert (layer._anim_view.width(), layer._anim_view.height()) == (1000, 750)

    def test_sync_geometry_manual_after_missed_resize(self, harness):
        """漏掉的 resize 由宿主手动 sync_geometry 收拢（resize 节流阶段二路径）"""
        host, layer, source, _clock = harness
        layer.apply_config({"animation": _anim()}, image_resolver=lambda p: p)
        host.resize(1024, 768)  # 未装 filter，层不跟随（复现原始缺陷）
        assert (layer.width(), layer.height()) == (800, 600)
        layer.sync_geometry()
        assert (layer.width(), layer.height()) == (1024, 768)
        assert (layer._anim_view.width(), layer._anim_view.height()) == (1024, 768)

class TestAnimViewFit:
    def test_cover_center_crop(self, qapp):
        """cover：源 640x360 画到 800x600，只取中间 480x360"""
        from plugins.qt_frontend.widgets.scene_layer import _AnimView

        view = _AnimView()
        view.configure("cover", "center")
        rect = view.source_rect((640, 360), (800, 600))
        assert (rect.x(), rect.y(), rect.width(), rect.height()) == (80, 0, 480, 360)

    def test_cover_position_aligns_vertically(self, qapp):
        """竖图在横窗里：top/bottom 决定取哪一段"""
        from plugins.qt_frontend.widgets.scene_layer import _AnimView

        view = _AnimView()
        expected = {"top": 0, "center": 250, "bottom": 500}
        for position, sy in expected.items():
            view.configure("cover", position)
            rect = view.source_rect((1000, 1000), (400, 200))
            assert rect.y() == sy, f"position={position} 起点错"
            assert rect.height() == 500

    def test_zero_size_is_safe(self, qapp):
        from plugins.qt_frontend.widgets.scene_layer import _AnimView

        view = _AnimView()
        rect = view.source_rect((0, 0), (800, 600))
        assert rect.width() >= 1 and rect.height() >= 1

    def test_contain_and_tile_do_not_crash(self, qapp):
        from PyQt5.QtGui import QImage as _QImage, QPainter

        from plugins.qt_frontend.widgets.scene_layer import _AnimView

        for fit in ("contain", "tile"):
            view = _AnimView()
            view.resize(320, 200)
            view.configure(fit, "top")
            view.set_frame(QImage(64, 36, QImage.Format_ARGB32))
            canvas = _QImage(320, 200, _QImage.Format_ARGB32_Premultiplied)
            painter = QPainter(canvas)
            view.render(painter)
            painter.end()

@pytest.mark.parametrize(
    "fit, position, width, height, dpr",
    [
        ("cover", "center", 251, 183, 1.25),
        ("cover", "top", 153, 41, 1),
        ("cover", "bottom", 23, 81, 1),
        ("contain", "center", 57, 43, 1.5),
        ("tile", "center", 121, 89, 1),
    ],
)
def test_partial_webp_repaint_matches_full_frame(qapp, tmp_path, monkeypatch, fit, position, width, height, dpr):
    from plugins.qt_frontend.widgets.anim_background import AnimationRegistry, BackgroundClock
    from plugins.qt_frontend.widgets.scene_layer import SceneLayer

    # 100 × 70 的透明 WebP，五个移动的半透明色块。前四帧指定显示后清除，
    # 因此只更新新色块的位置会留下旧色块。固定编码避免依赖测试机的 WebP 编码器。
    path = tmp_path / "moving.webp"
    path.write_bytes(base64.b64decode(
        "UklGRigBAABXRUJQVlA4WAoAAAASAAAAYwAARQAAQU5JTQYAAAAAAAAAAABBTk1GNAAAABIAAAoAAAgAABAAAFAAAANWUDhM"
        "GwAAAC8IAAQQDzAPgzdQAx/wEBIQ/B8texDR/4CcAgBBTk1GKgAAABUAAAwAAAgAAA8AAFAAAANWUDhMEQAAAC8IwAMQB9CR"
        "4hWq8IGI6H8AAEFOTUYqAAAAIwAADQAACAAADwAAUAAAA1ZQOEwRAAAALwjAAxAH0JviFarwgYjofwAAQU5NRioAAAAmAAAP"
        "AAAIAAAPAABQAAADVlA4TBEAAAAvCMADEAfQpeIVqvCBiOh/AABBTk1GKgAAABIAAAoAAAgAAA8AAFAAAAJWUDhMEQAAAC8I"
        "wAMQB9Cv4hWq8IGI6H8AAA=="
    ))
    registry = AnimationRegistry()
    host = QWidget()
    host.resize(width, height)
    layer = SceneLayer(host)
    monkeypatch.setattr(BackgroundClock, "instance", classmethod(lambda cls: _FakeClock()))
    monkeypatch.setattr(AnimationRegistry, "instance", classmethod(lambda cls: registry))
    layer.apply_config({"animation": _anim(str(path), fit=fit, position=position, opacity=0.7)}, lambda p: p)
    source = layer._anim_source
    view = layer._anim_view
    updates = []
    monkeypatch.setattr(view, "update", lambda rect=None: updates.append(view.rect() if rect is None else rect))
    canvas = QImage(math.ceil(width * dpr), math.ceil(height * dpr), QImage.Format_ARGB32_Premultiplied)
    canvas.setDevicePixelRatio(dpr)
    canvas.fill(0)
    reference = canvas.copy()

    def paint(surface, rect):
        painter = QPainter(surface)
        painter.setClipRect(rect)
        painter.fillRect(view.rect(), QColor("#447788"))
        view._render_frame(painter)
        painter.end()

    try:
        paint(canvas, view.rect())
        source._start_prefetch()
        partial_updates = 0
        for index in range(1, 13):
            deadline = time.monotonic() + 2
            while not source._prefetch:
                assert time.monotonic() < deadline
                time.sleep(0.002)
            assert source.advance(index * 1000)
            if index == 6:
                continue  # 模拟视图错过一帧后恢复
            updates.clear()
            source.notify([layer])
            if index in (1, 5, 7, 10) or fit == "tile":
                assert updates == [view.rect()]
            if updates != [view.rect()]:
                partial_updates += 1
            for rect in updates:
                paint(canvas, rect)
            paint(reference, view.rect())
            assert canvas == reference, f"第 {index} 帧局部重绘留下了错误像素"
        if fit != "tile":
            assert partial_updates > 0
    finally:
        layer.clear()
        registry.clear()
        if source._prefetch_thread is not None:
            source._prefetch_thread.join(2)
