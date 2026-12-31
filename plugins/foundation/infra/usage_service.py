# -*- coding: utf-8 -*-
"""
用量聚合服务（进程级单例）— 套餐用量 + 余额的全局缓存 / 轮询 / 信号广播。

痛点②：每个 tab 独立 60s 轮询套餐用量、每次切换独立查余额 →
N tab × 同一 provider 会发起 N 路重复请求（N 路线程 + N 路 HTTP）。
本服务把请求按 (provider_name, config_id) 聚合为**全局 1 路**：
- 缓存命中直接广播（所有窗口共享同一结果）
- 未命中由单例后台线程抓取，写缓存后广播
- active key 由单例定时器统一轮询，窗口主动查询时复用 TTL 内的缓存

关键约定：
- 缓存不缓存 None（失败不污染缓存，下次请求自动重试）
- in_flight 去重：同一 key 并发请求只发 1 路，防并发风暴
- get_instance() 首次调用必须在主线程（定时器 归属主线程）
- 服务只存 config 快照（dict copy），不持窗口引用；窗口关闭用
  unregister(config_id) 清理轮询注册，不影响其它窗口

与 coding_plan_fetcher 的关系：fetch（同步）/ fetch_async（每请求一线程）为
旧的多窗口独立调用入口；本服务在其上叠加缓存 + 聚合 + 单例轮询。
"""

from __future__ import annotations

import threading
import time
from functools import partial
from typing import Any, Callable, Dict, Optional, Tuple

from loguru import logger

from ..dependencies import provider_registry
from . import dispatch


class UsageService:
    """用量聚合服务（进程级单例，风格对齐 PluginManager.get_instance）"""

    # (provider_name, config_id, result) — result 为套餐用量 dict 或 None
    coding_plan_ready = dispatch.Event()
    # (provider_name, config_id, result) — result 为余额 dict / {"hide":...} / None
    balance_ready = dispatch.Event()

    _instance: Optional["UsageService"] = None

    # 主线程负责轮询与配置快照，后台线程只在此锁内提交结果。
    _lock = threading.Lock()
    _poll_timer: Optional[dispatch.Timer] = None

    # 轮询周期与缓存 TTL（秒）
    POLL_INTERVAL_MS = 60000
    # A2 惰性过期（可调）：缓存条目带时间戳，读取时判 TTL；过期且无活跃
    # 注册者的条目在读取/unregister 时顺手 pop（不主动清扫）。5 分钟裁决
    # 依据：用量数据变化粒度远大于 60s，拉长 TTL 减少重复抓取。
    PLAN_TTL_S = 300.0
    BALANCE_TTL_S = 300.0

    @classmethod
    def get_instance(cls) -> "UsageService":
        """获取全局唯一实例（首次调用应在主线程，定时器 归属主线程）"""
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    def __init__(self):
        # (provider_name, config_id) → (fetch_ts, result)
        self._plan_cache: Dict[Tuple[str, str], Tuple[float, Any]] = {}
        self._balance_cache: Dict[Tuple[str, str], Tuple[float, Any]] = {}
        # config_id → config 快照（dict copy，不持窗口引用）
        self._configs: Dict[str, dict] = {}
        # 首次请求即注册，慢请求跨过第一次 tick 时仍能继续轮询。
        self._active_plan_keys: set = set()
        # 正在轮询的 balance key（与 plan 同源 timer 统一驱动，60s 抓一次）
        self._active_balance_keys: set = set()
        # 每次请求持有独立标记。配置失效后，即使同名请求已重发，旧回执也不会覆盖它。
        self._in_flight_plan: dict[tuple[str, str], object] = {}
        self._in_flight_balance: dict[tuple[str, str], object] = {}

    @staticmethod
    def _resolve_fetcher(provider_name: str) -> Optional[Callable]:
        """套餐用量 fetcher：优先精确匹配，回退按 family 前缀匹配。

        服务商插件通过 ProviderDef.coding_plan_fetcher 注册；
        无插件声明时返回 None。
        """
        registry = provider_registry.ProviderRegistry.get_instance()
        return registry._resolve_coding_plan_fetcher(provider_name)

    def request_coding_plan(self, provider_name: str, config_id: str, config: dict, force: bool = False) -> None:
        """套餐用量。未注册时同步通知窗口隐藏圆环，轮询强制刷新。"""
        self._request((provider_name, config_id), config, force, balance=False)

    def request_balance(self, provider_name: str, config_id: str, config: dict, force: bool = False) -> None:
        """余额和用量的在途请求独立，同一配置可同时查询两者。"""
        self._request((provider_name, config_id), config, force, balance=True)

    def _request(self, key, config, force, *, balance):
        provider_name, config_id = key
        if balance:
            signal = self.balance_ready
            registry = provider_registry.ProviderRegistry.get_instance()
            fetcher = (
                partial(self._fetch_balance_sync, provider_name)
                if registry.has_balance_support(provider_name)
                else None
            )
            cache, ttl = self._balance_cache, self.BALANCE_TTL_S
            active, pending = self._active_balance_keys, self._in_flight_balance
        else:
            signal = self.coding_plan_ready
            fetcher = self._resolve_fetcher(provider_name)
            cache, ttl = self._plan_cache, self.PLAN_TTL_S
            active, pending = self._active_plan_keys, self._in_flight_plan
        if fetcher is None:
            signal.emit(provider_name, config_id, None)
            return

        snapshot = dict(config or {})
        if config_id:
            self._configs[config_id] = snapshot
        self._ensure_poll_timer()
        token = object()
        with self._lock:
            hit = None if force else cache.get(key)
            if hit is not None and time.monotonic() - hit[0] >= ttl:
                hit = None
            if hit is None:
                if key not in active:
                    cache.pop(key, None)
                if key in pending:
                    return
                pending[key] = token
            active.add(key)
        if hit is not None:
            signal.emit(provider_name, config_id, hit[1])
            return

        def finish(result):
            with self._lock:
                if pending.get(key) is not token:
                    return
                if result is not None:
                    cache[key] = (time.monotonic(), result)

            # 窗口可能在回执已排队、尚未投递时更换配置。只给主线程投递一次，
            # 到达后再验证请求身份，避免旧广播覆盖新值。
            def publish():
                with self._lock:
                    if pending.get(key) is not token:
                        return
                    del pending[key]
                signal.emit(provider_name, config_id, result)

            if dispatch.is_owner_thread() or not signal.has_listeners():
                publish()
            else:
                dispatch.post(publish)

        kind = "balance" if balance else "plan"

        def run():
            try:
                result = fetcher(snapshot.copy())
            except Exception as exc:
                logger.warning(f"[UsageService] {kind} fetch error: {exc}")
                result = None
            finish(result)

        try:
            threading.Thread(target=run, daemon=True, name=f"usage-{kind}-fetch").start()
        except RuntimeError as exc:
            logger.warning(f"[UsageService] {kind} worker unavailable: {exc}")
            finish(None)

    def _fetch_balance_sync(self, provider_name: str, config: dict) -> Optional[dict]:
        """同步查询余额（worker 线程执行，fetcher 由 providers 插件提供）。

        返回：
        - {"balance": float, "currency": str, "provider": str}  成功
        - {"hide": True, "provider": str, "tooltip": str|省略}  失败/无余额
        - None                                                 非白名单/无 API key
        """
        result = provider_registry.ProviderRegistry.get_instance().balance_fetch(provider_name, config)
        if isinstance(result, dict):
            result = dict(result)
            result.setdefault("provider", provider_name)
        return result

    # ========== 生命周期 ==========

    def invalidate(self, config_id: str) -> None:
        """配置变更后立即撤销缓存、在途请求及轮询，下次请求使用新配置。"""
        self._release(config_id, invalidate=True)

    def unregister(self, config_id: str) -> None:
        """最后一个窗口关闭时退出轮询，缓存未过期的结果供新窗口复用。"""
        self._release(config_id, invalidate=False)

    def _release(self, config_id, *, invalidate):
        if not config_id:
            return
        self._configs.pop(config_id, None)
        now = time.monotonic()
        with self._lock:
            for active in (self._active_plan_keys, self._active_balance_keys):
                active.difference_update([key for key in active if key[1] == config_id])
            for pending in (getattr(self, "_in_flight_plan", {}), getattr(self, "_in_flight_balance", {})):
                for key in tuple(pending):
                    if key[1] == config_id:
                        del pending[key]
            for cache, ttl in ((self._plan_cache, self.PLAN_TTL_S), (self._balance_cache, self.BALANCE_TTL_S)):
                for key in tuple(cache):
                    if key[1] == config_id and (invalidate or now - cache[key][0] >= ttl):
                        del cache[key]
        if self._poll_timer and not (self._active_plan_keys or self._active_balance_keys):
            self._poll_timer.stop()

    # ========== 轮询 ==========

    def _ensure_poll_timer(self) -> None:
        """确保轮询定时器存在（定时器 单例 singleShot，须主线程创建）"""
        if self._poll_timer is None:
            self._poll_timer = dispatch.Timer(self._on_poll_tick)
        if not self._poll_timer.active:
            self._poll_timer.start(self.POLL_INTERVAL_MS)

    def _on_poll_tick(self) -> None:
        """每个 active key 每轮强制刷新一次，仍在途的请求由 _request 去重。"""
        for active, request in (
            (self._active_plan_keys, self.request_coding_plan),
            (self._active_balance_keys, self.request_balance),
        ):
            for key in tuple(active):
                provider_name, config_id = key
                config = self._configs.get(config_id)
                if config is None:
                    active.discard(key)
                else:
                    request(provider_name, config_id, config, force=True)

        # 插件重载期间 fetcher 可能暂时缺席，轮询仍需续期。
        if self._active_plan_keys or self._active_balance_keys:
            self._ensure_poll_timer()
