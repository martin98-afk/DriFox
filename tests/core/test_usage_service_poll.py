# -*- coding: utf-8 -*-
"""
UsageService 轮询回归测试

Bug 背景：_poll_timer 是 singleShot QTimer，request_coding_plan 只有
「发起后台抓取」路径重启 timer；缓存命中 / in_flight / 无 fetcher 路径
直接 return，导致 tick 触发后 timer 永久死亡 → 用量圆环只有新建标签页
（重新走刷新路径且缓存已过期）时才刷新一次，之后再也不变。

修复：缓存命中 / in_flight 路径保持 timer 存活，_on_poll_tick 尾部兜底
重启。本文件用假 fetcher 验证三种场景下 timer 都能续轮。
"""

import threading
import time

import pytest
from PyQt5.QtCore import QTimer

from plugins.foundation.infra.usage_service import UsageService

PROVIDER = "test-provider"
CONFIG_ID = "cfg-1"
CONFIG = {"API_KEY": "test-key"}

EMPTY_PLAN = {"rolling": {"percent": 10, "reset_sec": 1000}}


@pytest.fixture(autouse=True)
def _reset_singleton():
    """每个测试独立单例，避免轮询 timer / 缓存串扰"""
    UsageService._instance = None
    yield
    UsageService._instance = None


def _make_svc(monkeypatch, fetcher):
    """构造单例并注入假 fetcher"""
    monkeypatch.setattr(UsageService, "_resolve_fetcher", staticmethod(lambda name: fetcher))
    return UsageService.get_instance()


def _wait(fn, timeout=3.0):
    """轮询等待条件成立（后台线程写缓存/注册 active key）"""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if fn():
            return
        time.sleep(0.01)
    raise AssertionError("等待超时")


def test_poll_timer_survives_cache_hit(monkeypatch):
    """核心回归：tick 时缓存未过期（命中分支）→ timer 必须续轮"""
    svc = _make_svc(monkeypatch, lambda config: dict(EMPTY_PLAN))

    svc.request_coding_plan(PROVIDER, CONFIG_ID, CONFIG)
    _wait(lambda: (PROVIDER, CONFIG_ID) in svc._active_plan_keys)
    assert svc._poll_timer is not None
    assert svc._poll_timer.isActive()

    # 模拟 singleShot 触发完毕（触发后即 inactive）
    svc._poll_timer.stop()
    assert not svc._poll_timer.isActive()

    # tick：抓取刚完成，缓存 age < TTL → 走缓存命中分支
    svc._on_poll_tick()

    # 修复后：timer 存活，下一轮 60s 后继续
    assert svc._poll_timer.isActive(), "缓存命中后轮询 timer 必须续轮（回归）"


def test_new_request_cache_hit_recovers_poll_after_unregister(monkeypatch):
    """窗口关闭(unregister)后新窗口命中缓存 → 恢复 active 轮询"""
    svc = _make_svc(monkeypatch, lambda config: dict(EMPTY_PLAN))
    svc.request_coding_plan(PROVIDER, CONFIG_ID, CONFIG)
    _wait(lambda: (PROVIDER, CONFIG_ID) in svc._active_plan_keys)

    # 窗口关闭：active key 被清理，缓存保留
    svc.unregister(CONFIG_ID)
    assert (PROVIDER, CONFIG_ID) not in svc._active_plan_keys
    # timer 停掉模拟已死亡
    svc._poll_timer.stop()

    # 新窗口/新标签页请求：缓存命中
    svc.request_coding_plan(PROVIDER, CONFIG_ID, CONFIG)

    assert (PROVIDER, CONFIG_ID) in svc._active_plan_keys, "缓存命中应恢复 active 注册"
    assert svc._poll_timer.isActive(), "缓存命中后轮询 timer 必须重启（回归）"


def test_inflight_keeps_timer_alive(monkeypatch):
    """并发去重路径（in_flight）不杀死轮询 timer"""
    gate = threading.Event()
    calls = []

    def slow_fetcher(config):
        calls.append(1)
        gate.wait(timeout=2.0)  # 挂起，制造 in_flight 窗口
        return dict(EMPTY_PLAN)

    svc = _make_svc(monkeypatch, slow_fetcher)

    svc.request_coding_plan(PROVIDER, CONFIG_ID, CONFIG)
    _wait(lambda: (PROVIDER, CONFIG_ID) in svc._in_flight_plan)

    # 第二次请求：命中 in_flight 分支
    svc.request_coding_plan(PROVIDER, CONFIG_ID, CONFIG)
    assert len(calls) == 1, "in_flight 去重后不应重复发起抓取"
    assert svc._poll_timer.isActive(), "in_flight 去重路径也必须保持轮询 timer 存活"

    gate.set()


def test_plan_not_blocked_by_balance_in_flight(monkeypatch):
    """回归：balance 抓取中不得挡掉同 config 的 plan 请求。

    _update_balance_display 先 request_balance（未缓存 → 进 in_flight）再
    request_coding_plan；共用 _in_flight 时 plan 被判 in_flight 直接丢弃，
    套餐圆环停在旧模型值且 key 不进 active 轮询集合。
    """
    plan_gate = threading.Event()
    balance_gate = threading.Event()
    plan_calls = []

    def slow_plan(config):
        plan_calls.append(1)
        plan_gate.wait(timeout=2.0)
        return dict(EMPTY_PLAN)

    def slow_balance(self, provider_name, config):
        balance_gate.wait(timeout=2.0)
        return {"balance": 1.0, "currency": "$", "provider": PROVIDER}

    class _FakeRegistry:
        @staticmethod
        def has_balance_support(name):
            return True

    from plugins.conversation_engine.registries.provider_registry import ProviderRegistry

    monkeypatch.setattr(UsageService, "_resolve_fetcher", staticmethod(lambda name: slow_plan))
    monkeypatch.setattr(UsageService, "_fetch_balance_sync", slow_balance)
    monkeypatch.setattr(ProviderRegistry, "get_instance", staticmethod(lambda: _FakeRegistry()))

    svc = UsageService.get_instance()

    # 模拟 _update_balance_display 顺序：先 balance 后 plan
    svc.request_balance(PROVIDER, CONFIG_ID, CONFIG)
    _wait(lambda: (PROVIDER, CONFIG_ID) in svc._in_flight_balance)
    svc.request_coding_plan(PROVIDER, CONFIG_ID, CONFIG)

    _wait(lambda: len(plan_calls) == 1)
    assert (PROVIDER, CONFIG_ID) in svc._in_flight_plan

    plan_gate.set()
    balance_gate.set()
    _wait(lambda: (PROVIDER, CONFIG_ID) in svc._plan_cache)
    _wait(lambda: (PROVIDER, CONFIG_ID) in svc._balance_cache)
    _wait(lambda: (PROVIDER, CONFIG_ID) in svc._active_plan_keys)


def test_poll_tick_tail_backstop(monkeypatch):
    """兜底：tick 尾部只要有 active key 就一定续轮（即使 tick 内全 return）"""
    svc = _make_svc(monkeypatch, lambda config: dict(EMPTY_PLAN))
    svc.request_coding_plan(PROVIDER, CONFIG_ID, CONFIG)
    _wait(lambda: (PROVIDER, CONFIG_ID) in svc._active_plan_keys)

    QTimer.singleShot(0, lambda: None)  # 确保 timer 对象就绪
    svc._poll_timer.stop()
    svc._on_poll_tick()
    assert svc._poll_timer.isActive()


def test_failed_fetch_registers_active_key_for_retry(monkeypatch):
    """核心回归：fetcher 返回 None（网络失败/配置缺失）也必须注册 active key，
    否则 key 脱离轮询集合 → tick 永不重试 → 圆环停止更新直到新建标签页。"""
    calls = []

    def flaky_fetcher(config):
        calls.append(1)
        return None  # 模拟抓取失败

    svc = _make_svc(monkeypatch, flaky_fetcher)

    svc.request_coding_plan(PROVIDER, CONFIG_ID, CONFIG)
    _wait(lambda: (PROVIDER, CONFIG_ID) in svc._active_plan_keys)
    assert len(calls) == 1
    assert (PROVIDER, CONFIG_ID) not in svc._plan_cache, "失败不写缓存（保持可重拉）"
    assert svc._poll_timer.isActive(), "失败后轮询 timer 必须存活"

    # 下一轮 tick：key 在轮询集合中 → 再次发起抓取（自动重试）
    svc._poll_timer.stop()
    svc._on_poll_tick()
    _wait(lambda: len(calls) == 2)
    assert svc._poll_timer.isActive(), "重试路径轮询继续"


def test_poll_tick_force_bypasses_cache(monkeypatch):
    """根因 C：TTL(60s) 与 tick 周期(60s) 同长 + 抓取耗时 → tick 时缓存
    age 恒 < TTL → 旧行为永远命中缓存广播旧值，实际每 2 轮才真刷新。
    force=True 后 tick 每轮必重拉。"""
    calls = []

    def counting_fetcher(config):
        calls.append(1)
        return dict(EMPTY_PLAN)

    svc = _make_svc(monkeypatch, counting_fetcher)

    # 首次请求：抓取 1 次，写缓存
    svc.request_coding_plan(PROVIDER, CONFIG_ID, CONFIG)
    _wait(lambda: len(calls) == 1)
    assert (PROVIDER, CONFIG_ID) in svc._plan_cache

    # tick 模拟：缓存 age < TTL（刚写完）→ 非 force 会命中缓存不重拉
    svc._poll_timer.stop()
    svc._on_poll_tick()
    _wait(lambda: len(calls) == 2)
    assert len(calls) == 2, "tick(force=True) 必须跳过缓存命中强制重拉（回归）"
    assert svc._poll_timer.isActive(), "tick 后轮询 timer 继续"


def test_force_request_ignores_cache_hit(monkeypatch):
    """force=True 直接请求：缓存未过期也重拉（等价 tick 路径语义）"""
    calls = []

    def counting_fetcher(config):
        calls.append(1)
        return dict(EMPTY_PLAN)

    svc = _make_svc(monkeypatch, counting_fetcher)

    svc.request_coding_plan(PROVIDER, CONFIG_ID, CONFIG)
    _wait(lambda: len(calls) == 1)

    svc.request_coding_plan(PROVIDER, CONFIG_ID, CONFIG, force=True)
    _wait(lambda: len(calls) == 2)
    assert len(calls) == 2, "force=True 时缓存未过期也必须重拉（回归）"

    # 对照：非 force 缓存未过期 → 不重拉（保留原行为）
    svc.request_coding_plan(PROVIDER, CONFIG_ID, CONFIG)
    time.sleep(0.05)
    assert len(calls) == 2, "非 force 缓存命中不应重拉"
