# -*- coding: utf-8 -*-
"""WebViewPool idle 延迟清池（#26）回归测试。

背景：关 tab 后 viewer 入 WebViewPool 保活，池内 renderer 进程（单个
65~217MB）原本只有关闭最后一个 tab 才清池 → 「关闭对话后内存不回落」。
每页按归还时间独立计时，保留尚在复用窗口内的页面。测试直接驱动
单发定时器的回调，验证回收、复用和 PID 移交，不等待真实的回收窗口。
"""

import os
import sys
import time
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import plugins.qt_frontend.widgets.webview_pool as pool_mod  # noqa: E402
from plugins.qt_frontend.widgets.webview_pool import (  # noqa: E402
    _IDLE_GC_DELAY_MS,
    WebViewPool,
)
from PyQt5.QtWidgets import QApplication, QWidget  # noqa: E402


@pytest.mark.parametrize(
    ("seconds", "expected_ms"),
    [(None, 5000), ("0.5", 500), ("0", 0), ("-1", 0), ("360", 300_000), ("nan", 5000)],
)
def test_idle_gc_converts_seconds_to_milliseconds(monkeypatch, seconds, expected_ms):
    if seconds is None:
        monkeypatch.delenv("DRIFOX_WEBVIEW_POOL_IDLE_SECONDS", raising=False)
    else:
        monkeypatch.setenv("DRIFOX_WEBVIEW_POOL_IDLE_SECONDS", seconds)
    assert pool_mod._load_idle_gc_delay_ms() == expected_ms


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app

class _StubViewer(QWidget):
    """只实现池用到的接口（不触碰真实 WebEngine）。"""

    def __init__(self, pid=0):
        super().__init__()
        self._light_skeleton = False
        self._renderer_pid = pid
        self._context_lost = False
        self._page_dead = False

    def page(self):
        return None if self._page_dead else object()

    def reset_for_reuse(self):
        pass

@pytest.fixture
def pool(qapp):
    """每用例重置单例状态 + 停掉在途 timer，防跨用例串味。"""
    p = WebViewPool.get_instance()
    p._cancel_idle_gc()
    p.clear()
    WebViewPool.set_enabled(True)
    p._failures = 0
    p._idle_gc_timer = None
    for key in p._stats:
        p._stats[key] = 0
    yield p
    p._cancel_idle_gc()
    p.clear()


def test_chat_pool_releases_frame_and_renders_again_on_reuse(pool, qtbot):
    from plugins.qt_frontend.widgets.servo_view import servo_host_path

    if servo_host_path() is None:
        pytest.skip("需要 Servo 宿主")
    from plugins.qt_frontend.widgets.card_viewers import CodeWebViewer

    owner = QWidget()
    qtbot.addWidget(owner)
    viewer = CodeWebViewer(owner, _shared_chat_owner=owner)
    owner.resize(500, 300)
    viewer.resize(480, 260)
    owner.show()
    qtbot.waitUntil(lambda: viewer._is_js_ready and not viewer._image.isNull(), timeout=15000)
    assert pool.release(viewer, chat_owner=owner)
    assert viewer._frames_paused
    assert viewer._frame_mapping is None
    assert viewer._image.isNull()

    assert pool.acquire(chat_owner=owner) is viewer
    viewer.setParent(owner)
    viewer.setUpdatesEnabled(True)
    viewer.show()
    assert not viewer._frames_paused
    viewer.append_chunk("复用后的正文")
    qtbot.waitUntil(lambda: not viewer._image.isNull(), timeout=10000)
    qtbot.waitUntil(lambda: "复用后的正文" in (viewer._run_js_sync("document.body.innerText") or ""))


class TestEnvSwitch:
    def test_enabled_by_default_releases_schedule_gc(self, pool):
        """默认开：release 成功入池后挂出单发 timer，间隔使用默认短窗口"""
        assert pool.release(_StubViewer()) is True
        timer = pool._idle_gc_timer
        assert timer is not None
        assert timer.isActive()
        assert timer.isSingleShot()
        assert timer.interval() == _IDLE_GC_DELAY_MS

    def test_env_off_disables_scheduling(self, pool, monkeypatch):
        """env 关（_IDLE_GC_ENABLED=False）：完全回现状，不挂 timer，入池行为不变"""
        monkeypatch.setattr(pool_mod, "_IDLE_GC_ENABLED", False)
        assert pool.release(_StubViewer()) is True
        assert pool._idle_gc_timer is None
        assert pool.size() == 1

class TestScheduleAndCancel:
    def test_multiple_releases_merge_into_one_timer(self, pool):
        """多次 release 共用同一 timer 实例"""
        pool.release(_StubViewer())
        t1 = pool._idle_gc_timer
        pool.release(_StubViewer())
        assert pool._idle_gc_timer is t1
        assert t1.isActive()

    def test_acquire_hit_cancels_pending_gc(self, pool):
        """短窗口内重开 tab：acquire 命中 → 取消待执行清池"""
        v = _StubViewer()
        pool.release(v)
        assert pool._idle_gc_timer.isActive()
        assert pool.acquire() is v
        assert not pool._idle_gc_timer.isActive()

    def test_partial_acquire_keeps_remaining_viewers_scheduled(self, pool):
        """仅复用一部分页面时，剩下的页面仍须按原窗口回收。"""
        first = _StubViewer()
        remaining = _StubViewer()
        pool.release(first)
        pool.release(remaining)
        assert pool.acquire() is first
        assert pool.size() == 1
        assert pool._idle_gc_timer.isActive(), "部分取用不可取消剩余页面的回收"

    def test_other_bucket_still_has_idle_gc_after_acquire(self, pool):
        """full 桶清空不能取消 light 桶剩余页面的回收。"""
        full = _StubViewer()
        light = _StubViewer()
        pool.release(full)
        pool.release(light, light=True)
        assert pool.acquire() is full
        assert pool.size(light=True) == 1
        assert pool._idle_gc_timer.isActive()

class TestIdleGc:
    def test_fresh_member_reschedules_and_keeps(self, pool):
        """GC 提前唤醒时保留新鲜成员，再等剩余时间"""
        v = _StubViewer()
        pool.release(v)
        v._pool_idle_since = time.time()  # 强制新鲜
        pool._idle_gc_timer.stop()  # 模拟「到点但成员新鲜」
        pool._idle_gc()
        assert pool.size() == 1, "新鲜成员不得被清"
        assert pool._idle_gc_timer.isActive(), "应重排下一窗"

    def test_all_expired_clears_pool(self, pool):
        """全部成员过期 → clear() 清池"""
        v = _StubViewer(pid=4242)
        pool.release(v)
        v._pool_idle_since = time.time() - (_IDLE_GC_DELAY_MS / 1000.0) - 1
        pool._idle_gc()
        assert pool.size() == 0

    def test_member_without_stamp_treated_as_expired(self, pool):
        """升级前老实例无 _pool_idle_since 打点 → 视为过期可清（销毁对象方向安全）"""
        v = _StubViewer()
        pool.release(v)
        v._pool_idle_since = 0
        pool._idle_gc()
        assert pool.size() == 0

    def test_expired_page_released_while_other_bucket_remains_reusable(self, pool, monkeypatch):
        old = _StubViewer(pid=431)
        recent = _StubViewer(pid=432)
        assert pool.release(old)
        timer = pool._idle_gc_timer
        timer.start(50)
        assert pool.release(recent, light=True)
        assert timer.interval() == 50
        now = time.time()
        old._pool_idle_since = now - _IDLE_GC_DELAY_MS / 1000 - 1
        recent._pool_idle_since = now - _IDLE_GC_DELAY_MS / 1000 + 12
        disposed = []
        monkeypatch.setattr(pool, "_safe_delete", disposed.append)
        pool._idle_gc()
        assert pool.size() == 0 and disposed == [old]
        assert timer.isActive() and 11_000 <= timer.interval() <= 12_000
        assert pool.acquire(light=True) is recent
        assert not timer.isActive()


def test_large_chat_mapping_expires_early_without_retiming_normal_pages(pool, monkeypatch):
    monkeypatch.delenv("DRIFOX_WEBVIEW_POOL_IDLE_SECONDS", raising=False)
    small, large = _StubViewer(), _StubViewer()
    large._frame_capacity = 2 * 1024 * 1024
    assert pool.release(small) and pool.release(large)
    assert pool._idle_gc_timer.interval() == 1000
    large._pool_idle_since = small._pool_idle_since = time.time() - 2
    pool._idle_gc()
    assert pool.size() == 1 and pool.acquire() is small


def test_large_page_keeps_explicit_idle_setting(pool, monkeypatch):
    monkeypatch.setenv("DRIFOX_WEBVIEW_POOL_IDLE_SECONDS", "5")
    page = _StubViewer()
    page._frame_capacity = 2 * 1024 * 1024
    assert pool.release(page)
    assert pool._idle_gc_timer.interval() == _IDLE_GC_DELAY_MS
    assert pool.acquire() is page and "_pool_large_frame" not in vars(page)
