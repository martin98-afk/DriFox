# -*- coding: utf-8 -*-
"""动画背景播放器单测

覆盖路径共享（多区域同素材只解码一次）、帧率 clamp、时钟启停。
动画素材用单帧 PNG 代替：读取语义与动画 WebP 一致（读完重开回到首帧），
避免测试依赖 ffmpeg。
"""

import time

import pytest

from PyQt5.QtGui import QImage

from plugins.qt_frontend.widgets.anim_background import (
    FPS_CAP,
    IDLE_TICK_MS,
    TICK_MS,
    UNFOCUSED_TICK_MS,
    AnimationRegistry,
    AnimationSource,
    BackgroundClock,
    reset_for_tests,
)

class _FakeLayer:
    def __init__(self, visible=True):
        self._visible = visible
        self.frames = []

    def isVisible(self):
        return self._visible

    def window(self):
        return None

    def on_animation_frame(self, image):
        self.frames.append(image)

@pytest.fixture()
def png(tmp_path):
    path = tmp_path / "frame.png"
    img = QImage(32, 18, QImage.Format_ARGB32)
    img.fill(0xFF336699)
    assert img.save(str(path))
    return str(path)

@pytest.fixture(autouse=True)
def _clean(qapp, monkeypatch):
    from plugins.qt_frontend.utils.design_tokens import Animations

    monkeypatch.setattr(Animations, "_reduce_motion", False)
    monkeypatch.setattr(Animations, "_motion_override", staticmethod(lambda: False))
    reset_for_tests()
    yield
    reset_for_tests()

@pytest.fixture()
def focused_app(monkeypatch):
    """模拟本应用有激活窗口（offscreen/CI 无真实焦点窗口，activeWindow()
    恒为 None → 失焦档恒触发，全速档测试必须 mock）"""
    from PyQt5.QtWidgets import QApplication, QWidget

    sentinel = QWidget()
    monkeypatch.setattr(QApplication, "activeWindow", classmethod(lambda cls: sentinel))
    yield sentinel
    sentinel.deleteLater()


@pytest.fixture()
def frame_clock(monkeypatch):
    """只控制调度器的时钟，后台真实解码仍使用系统时间。"""
    from types import SimpleNamespace

    from plugins.qt_frontend.widgets import anim_background

    clock = SimpleNamespace(ms=0)
    monkeypatch.setattr(anim_background, "time", SimpleNamespace(monotonic=lambda: clock.ms / 1000))
    return clock


def _wait_for_frame(source):
    """只在真实生产者测试中等待帧就绪，避免把线程调度误判为丢帧。"""
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        with source._prefetch_lock:
            if source._prefetch:
                return
        time.sleep(0.002)
    pytest.fail("预解码线程未交付帧")


class TestAnimationSource:
    def test_loads_first_frame(self, png):
        src = AnimationRegistry.instance().acquire(png, 12)
        assert src.failed is False
        assert src.current is not None
        assert src.current.width() == 32

    def test_fps_clamped(self, png):
        assert AnimationSource(png, 60).fps == FPS_CAP
        assert AnimationSource(png, 0).fps == 1

    def test_missing_file_marked_failed(self, tmp_path):
        src = AnimationSource(str(tmp_path / "nope.webp"), 12)
        assert src.failed is True
        assert src.current is None

    def test_advance_respects_interval(self, png):
        src = AnimationRegistry.instance().acquire(png, 12)
        src._start_prefetch()
        _wait_for_frame(src)
        assert src.advance(1_000_000) is True
        # 同一毫秒内不应重复推进
        assert src.advance(1_000_000) is False

    def test_loops_after_last_frame(self, png):
        src = AnimationRegistry.instance().acquire(png, 60)
        src._start_prefetch()
        now = 0
        ok = 0
        for _ in range(5):
            _wait_for_frame(src)
            now += 100
            if src.advance(now):
                ok += 1
        assert ok == 5, "读完应重开回到首帧继续播"

def test_buffering_keeps_frame_sequence(tmp_path, monkeypatch):
    Image = pytest.importorskip("PIL.Image")
    path = tmp_path / "sequence.gif"
    colors = [20, 60, 100, 140]
    frames = [Image.new("RGB", (8, 8), (color, 90, 31)) for color in colors]
    frames[0].save(path, save_all=True, append_images=frames[1:], duration=80, loop=0)
    source = AnimationRegistry.instance().acquire(str(path), 12)
    assert source.current.pixelColor(0, 0).red() == colors[0]
    source._start_prefetch()
    for i in range(1, 9):
        _wait_for_frame(source)
        if i == 3:
            # 生产者迟一拍：画面保留，恢复后仍从准确的下一帧继续。
            before = source.current
            with monkeypatch.context() as patch:
                patch.setattr(source, "_take_prefetched", lambda: None)
                assert not source.advance(i * 1000 - 200)
            assert source.current is before
        assert source.advance(i * 1000)
        assert source.current.pixelColor(0, 0).red() == colors[i % len(colors)]


class TestRegistrySharing:
    def test_same_path_shares_source(self, png):
        reg = AnimationRegistry()
        a = reg.acquire(png, 12)
        b = reg.acquire(png, 12)
        assert a is b

    def test_prune_drops_unsubscribed(self, png):
        reg = AnimationRegistry()
        src = reg.acquire(png, 12)
        reg.prune()
        assert reg.acquire(png, 12) is not src

class TestClockLifecycle:
    def test_shared_source_only_notifies_visible_layers(self, png):
        src = AnimationRegistry.instance().acquire(png)
        clock = BackgroundClock.instance()
        layers = [_FakeLayer(visible=i == 0) for i in range(8)]
        for layer in layers:
            src.subscribe(layer)
        clock.track(src)
        _wait_for_frame(src)
        clock._tick()
        assert [len(layer.frames) for layer in layers] == [1, 0, 0, 0, 0, 0, 0, 0]

    def test_reduced_motion_keeps_poster_and_obeys_live_override(self, png, monkeypatch):
        from plugins.qt_frontend.utils.design_tokens import Animations

        monkeypatch.setattr(Animations, "_reduce_motion", True)
        clock = BackgroundClock.instance()
        source = AnimationRegistry.instance().acquire(png)
        layer = _FakeLayer()
        source.subscribe(layer)
        clock.track(source)
        poster = source.current
        clock._tick()
        assert source.current is poster
        assert not layer.frames and source._prefetch_thread is None
        assert clock._timer.interval() == IDLE_TICK_MS

        monkeypatch.setattr(Animations, "_motion_override", staticmethod(lambda: True))
        clock._tick()
        _wait_for_frame(source)
        source.next_frame_ms = 0
        clock._tick()
        assert layer.frames

        monkeypatch.setattr(Animations, "_motion_override", staticmethod(lambda: False))
        current = source.current
        source.next_frame_ms = 0
        clock._tick()
        assert source.current is current
        assert clock._timer.interval() == IDLE_TICK_MS
        with source._prefetch_lock:
            assert not source._playback_layers
            assert all(not frame.scaled for frame in source._prefetch)

    def test_shared_source_only_prescales_visible_geometry(self, png):
        source = AnimationRegistry.instance().acquire(png)
        small, large = _FakeLayer(), _FakeLayer(visible=False)
        for layer, size in [(small, (64, 36)), (large, (256, 144))]:
            source.subscribe(layer)
            source.register_geometry(id(layer), (*size, "cover", "center"))
        clock = BackgroundClock.instance()
        clock.track(source)
        _wait_for_frame(source)
        source.advance(1000)
        assert {key[2:4] for key in source._pending_map} == {(64, 36)}

        large._visible = True
        clock.track(source)
        # 队首可能是变更前已预读的帧；新的几何须出现在随后的预读帧中。
        for i in range(1, 7):
            _wait_for_frame(source)
            source.advance(1000 + 100 * i)
            if {key[2:4] for key in source._pending_map} == {(64, 36), (256, 144)}:
                break
        else:
            pytest.fail("显示的大窗口未恢复预缩放")

    def test_destroyed_qt_layer_releases_decoder_with_python_reference(self, png):
        from PyQt5 import sip
        from PyQt5.QtWidgets import QWidget

        reg = AnimationRegistry.instance()
        src = reg.acquire(png)
        layer = QWidget()
        layer.show()
        src.subscribe(layer)
        src.register_geometry(id(layer), (32, 32, "cover", "center"))
        clock = BackgroundClock.instance()
        clock.track(src)
        sip.delete(layer)
        clock._tick()
        assert not src._geometries
        assert png not in reg._sources
        src._prefetch_thread.join(timeout=2)
        assert not src._prefetch_thread.is_alive()
        assert not src._prefetch

    def test_track_starts_timer(self, png):
        clock = BackgroundClock()
        clock.track(AnimationSource(png, 12))
        assert clock._timer.isActive()

    def test_idles_when_no_subscriber(self, png):
        """无订阅者：降频轮询而非停表（停表后无人能重启 → 永久卡帧）"""
        clock = BackgroundClock()
        src = AnimationSource(png, 12)
        clock.track(src)
        clock._tick()
        assert clock._timer.isActive()
        assert clock._timer.interval() == IDLE_TICK_MS

    def test_idles_when_subscriber_hidden(self, png):
        """订阅者隐藏：降频轮询而非停表"""
        clock = BackgroundClock()
        src = AnimationRegistry.instance().acquire(png, 12)
        layer = _FakeLayer(visible=False)
        src.subscribe(layer)
        clock.track(src)
        clock._tick()
        assert clock._timer.isActive()
        assert clock._timer.interval() == IDLE_TICK_MS

    def test_resumes_after_becoming_visible(self, png, focused_app, frame_clock):
        """最小化→停跳降频→恢复可见→下一拍回全速并继续推帧（卡死回归）"""
        clock = BackgroundClock()
        src = AnimationRegistry.instance().acquire(png, 60)
        layer = _FakeLayer(visible=False)
        src.subscribe(layer)
        clock.track(src)
        clock._tick()
        assert clock._timer.interval() == IDLE_TICK_MS
        assert src._prefetch_thread is None
        layer._visible = True
        frame_clock.ms += IDLE_TICK_MS
        clock._tick()
        _wait_for_frame(src)
        frame_clock.ms += TICK_MS
        clock._tick()
        assert clock._timer.interval() == TICK_MS
        assert layer.frames, "恢复可见后应继续收到帧"

    def test_track_from_idle_restores_full_speed(self, png):
        """时钟在 idle 轮询中挂入新源：立即回全速，无需等 500ms"""
        clock = BackgroundClock()
        hidden = _FakeLayer(visible=False)
        src_a = AnimationSource(png, 12)
        src_a.subscribe(hidden)
        clock.track(src_a)
        clock._tick()
        assert clock._timer.interval() == IDLE_TICK_MS
        clock.track(AnimationSource(png, 12))
        assert clock._timer.interval() == TICK_MS

    @pytest.mark.parametrize("work_ms", [0, 4, TICK_MS + 5])
    def test_keeps_running_and_pushes_frames(self, png, focused_app, frame_clock, work_ms):
        class TimedLayer(_FakeLayer):
            def on_animation_frame(self, image):
                super().on_animation_frame(image)
                frame_clock.ms += work_ms

        clock = BackgroundClock()
        src = AnimationRegistry.instance().acquire(png, 60)
        layer = TimedLayer(visible=True)
        src.subscribe(layer)
        clock.track(src)
        _wait_for_frame(src)
        clock._tick()
        assert clock._timer.isActive()
        # 处理帧的时间计入当前周期，超期后应尽快调度下一拍。
        assert clock._timer.interval() == max(1, TICK_MS - work_ms)
        assert layer.frames, "可见订阅者应收到帧"

    @pytest.mark.parametrize("fps", [3, 12, 15])
    def test_focused_clock_wakes_for_each_due_frame(self, png, focused_app, frame_clock, fps):
        clock = BackgroundClock()
        source = AnimationRegistry.instance().acquire(png, fps)
        layer = _FakeLayer()
        source.subscribe(layer)
        clock.track(source)
        ticks = 0
        while frame_clock.ms < 4000:
            _wait_for_frame(source)
            clock._tick()
            ticks += 1
            frame_clock.ms += clock._timer.interval()
        assert abs(len(layer.frames) - fps * 4) <= 1
        assert ticks <= len(layer.frames) + 1
        clock.stop()

    def test_unfocused_throttles(self, png, monkeypatch, frame_clock):
        """可见但失焦：降帧 3 倍（12fps→4fps），timer 唤醒同步降；
        切回后最多一个降档间隔恢复全速"""
        from PyQt5.QtWidgets import QApplication, QWidget

        monkeypatch.setattr(QApplication, "activeWindow", classmethod(lambda cls: None))
        clock = BackgroundClock()
        src = AnimationRegistry.instance().acquire(png, 60)
        layer = _FakeLayer(visible=True)
        src.subscribe(layer)
        clock.track(src)
        _wait_for_frame(src)
        clock._tick()
        assert clock._timer.interval() == UNFOCUSED_TICK_MS
        assert layer.frames, "失焦档仍在推帧（只是降频，不是停表）"
        # 恢复焦点 → 下一拍回全速
        sentinel = QWidget()
        monkeypatch.setattr(QApplication, "activeWindow", classmethod(lambda cls: sentinel))
        frame_clock.ms += UNFOCUSED_TICK_MS
        _wait_for_frame(src)
        clock._tick()
        assert clock._timer.interval() == TICK_MS
        sentinel.deleteLater()

    def test_dead_subscriber_is_dropped(self, png):
        clock = BackgroundClock()
        src = AnimationRegistry.instance().acquire(png, 60)
        layer = _FakeLayer(visible=True)
        src.subscribe(layer)
        clock.track(src)
        del layer
        clock._tick()
        assert src.has_subscribers() is False


class TestPrefetchDecode:
    """预解码线程：把 WebP 解码从主线程移走（2026-11-09）。

    断言只锁「行为契约」，不锁具体毫秒数（机器间差异大）：
    1. 队列能被后台线程填满（说明线程真的在跑、真的产帧）；
    2. 推进优先消费队列，且帧内容正确（不是空图）；
    3. prune / clear 必须停掉线程，否则主题切换后线程变成孤儿继续烧 CPU。
    """

    def test_background_thread_fills_queue(self, png):
        src = AnimationRegistry.instance().acquire(png, 15)
        try:
            src._start_prefetch()
            assert src._prefetch_thread is not None
            # 等后台把队列填到上限（单帧极小，给足 2s）
            deadline = time.time() + 2.0
            while time.time() < deadline:
                with src._prefetch_lock:
                    if len(src._prefetch) >= 1:
                        break
                time.sleep(0.02)
            with src._prefetch_lock:
                assert len(src._prefetch) >= 1, "预解码线程没有产出任何帧"
        finally:
            src.stop_prefetch()

    def test_advance_consumes_prefetch_queue(self, png):
        src = AnimationRegistry.instance().acquire(png, 60)
        try:
            src._start_prefetch()
            # 等队列有货，再推进；推进后队列应减少
            deadline = time.time() + 2.0
            while time.time() < deadline:
                with src._prefetch_lock:
                    if len(src._prefetch) >= 1:
                        break
                time.sleep(0.02)
            with src._prefetch_lock:
                before = len(src._prefetch)
            assert before >= 1
            assert src.advance(1_000_000) is True
            assert src.current is not None and not src.current.isNull()
        finally:
            src.stop_prefetch()

    def test_stop_prefetch_terminates_thread(self, png):
        src = AnimationRegistry.instance().acquire(png, 15)
        src._start_prefetch()
        t = src._prefetch_thread
        assert t is not None and t.is_alive()
        src.stop_prefetch()
        t.join(timeout=3.0)
        assert not t.is_alive(), "stop_prefetch 后线程仍在跑（会变成孤儿烧 CPU）"

    def test_registry_prune_stops_threads(self, png):
        reg = AnimationRegistry()
        src = reg.acquire(png, 12)
        src._start_prefetch()
        t = src._prefetch_thread
        assert t is not None and t.is_alive()
        reg.prune()  # 无订阅者 → 回收并停线程
        t.join(timeout=3.0)
        assert not t.is_alive(), "prune 只从字典 pop 而不停线程 → 孤儿解码"

    def test_registry_clear_stops_threads(self, png):
        reg = AnimationRegistry()
        src = reg.acquire(png, 12)
        src._start_prefetch()
        t = src._prefetch_thread
        reg.clear()
        t.join(timeout=3.0)
        assert not t.is_alive()

    def test_missing_file_does_not_start_thread(self, tmp_path):
        src = AnimationSource(str(tmp_path / "nope.webp"), 12)
        assert src.failed is True
        assert src._prefetch_thread is None, "素材不可读时不得起解码线程"

@pytest.mark.parametrize("shared", [False, True])
def test_prefetch_copies_only_shared_decoder_pixels(png, monkeypatch, shared):
    from plugins.qt_frontend.widgets import anim_background

    buffers = []
    owners = []

    class Reader(anim_background.QImageReader):
        def read(self):
            image = super().read()
            if not image.isNull():
                if shared:
                    owners.append(QImage(image))
                buffers.append(int(image.constBits()))
            return image

    source = AnimationSource(png)
    monkeypatch.setattr(anim_background, "QImageReader", Reader)
    source._start_prefetch()
    try:
        _wait_for_frame(source)
        assert source.advance(1000)
        # 后台的第一次 read 跳过首图，第二张有效图才交付界面。
        assert (int(source.current.constBits()) == buffers[1]) == (not shared)
    finally:
        source.stop_prefetch()
        source._prefetch_thread.join(2)
