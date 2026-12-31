# -*- coding: utf-8 -*-
"""
Gateway 平台管理器

管理所有平台适配器。
"""

from __future__ import annotations

import asyncio
import sys
import threading
from time import monotonic, time
from typing import Any, Callable, Dict, List, Optional

from loguru import logger
from .platforms import platforms as catalog

from drifox_zero.sdk import (
    BasePlatformAdapter,
    SendResult,
)
from .message_handler import MessageHandler, account_of, active_source
from .session_manager import GatewaySession, GatewaySessionManager


class PlatformManager:
    """
    平台管理器

    负责：
    1. 加载和创建平台适配器
    2. 启动/停止平台连接
    3. 统一的消息路由
    """

    def __init__(
        self,
        process_message_callback: Optional[Callable] = None,
        send_message_callback: Optional[Callable] = None,
        hold_reload: Optional[Callable] = None,
    ):
        """
        初始化平台管理器

        Args:
            process_message_callback: 处理消息回调
            send_message_callback: 发送消息回调
        """
        self._adapters: Dict[str, BasePlatformAdapter] = {}
        self._last_received = {}
        self._recoveries = set()
        self._running = False
        self._closing = False
        self._stops = []
        self._connecting = {}  # platform_id -> (adapter, task, started_at)

        # 先校验并恢复路由；迁移失败时不能遗留后台线程。
        self._session_manager = GatewaySessionManager()

        # 持久事件循环（后台线程运行）
        self._loop = asyncio.new_event_loop()
        self._loop_thread = threading.Thread(target=self._run_loop, daemon=True)
        ready = threading.Event()
        self._loop.call_soon(ready.set)
        self._loop_thread.start()
        if not ready.wait(timeout=5):
            self._loop.call_soon_threadsafe(self._loop.stop)
            raise RuntimeError("平台事件循环启动超时")

        # 消息处理器
        self._hold_reload = hold_reload
        self._message_handler: Optional[MessageHandler] = None
        if process_message_callback and send_message_callback:
            self._message_handler = MessageHandler(
                session_manager=self._session_manager,
                process_message_callback=process_message_callback,
                send_message_callback=send_message_callback,
                hold_reload=hold_reload,
            )

        # 状态回调
        self._status_callbacks: List[Callable] = []

        # 加载适配器
        self._load_adapters()

    def _run_loop(self) -> None:
        """持久事件循环"""
        loop = self._loop
        asyncio.set_event_loop(loop)
        try:
            loop.run_forever()
        finally:
            # 事件循环由所属线程关闭，前端不负责 join 或跨线程 close。
            try:
                pending = asyncio.all_tasks(loop)
                for task in pending:
                    task.cancel()
                if pending:
                    loop.run_until_complete(asyncio.wait(pending, timeout=1))
            finally:
                loop.close()
                self._session_manager.close()
                self._loop = None

    def _run_coro(self, coro) -> Any:
        """在后台事件循环上执行协程，返回结果"""
        import concurrent.futures

        future = asyncio.run_coroutine_threadsafe(coro, self._loop)
        try:
            return future.result(timeout=30)
        except concurrent.futures.TimeoutError:
            logger.error("[PlatformManager] Coroutine timeout")
            return False

    def _schedule_coro(self, coro) -> None:
        """在后台事件循环上调度协程，不等待结果。

        loop 已停/已关时 run_coroutine_threadsafe 不会执行协程，也不报错，
        调用方以为「已启动」但平台永远连不上（启动后平台没起来、开关插件
        无反应的根因之一）。这里显式检查并留痕。
        """
        loop = self._loop
        if loop is None or loop.is_closed() or not loop.is_running():
            logger.error(
                "[PlatformManager] 后台事件循环不可用（closed={} running={}），任务丢弃",
                None if loop is None else loop.is_closed(),
                None if loop is None else loop.is_running(),
            )
            try:
                coro.close()
            except Exception:
                pass
            return
        asyncio.run_coroutine_threadsafe(coro, loop)

    def _load_adapters(self) -> None:
        """加载平台适配器（Phase E / E2 Task 5：纯 registry 分派，无内置回退段）"""

        for d in catalog.list_platforms():
            try:
                if not d.check_requirements():
                    logger.info(f"[PlatformManager] {d.display_name} adapter skipped (missing dependencies)")
                    continue
                self._adapters[d.platform_id] = d.adapter_factory()
                logger.info(f"[PlatformManager] {d.display_name} adapter loaded (plugin)")
            except Exception as e:
                logger.warning(f"[PlatformManager] {d.display_name} 插件加载失败: {e}")

    def _ensure_adapter(self, platform: str) -> Optional[BasePlatformAdapter]:
        """确保某平台 adapter 已加载到 _adapters；缺失或配置已失效时按 registry def 加载/重建。

        解决“热安装/热注册平台晚于 manager 单例创建”时 _adapters 不更新、
        start 静默失败（必须重启 manager 才生效）的根因：启用即加载即启动。
        adapter 已存在且未在运行时直接返回；已存在但配置无效（validate_config
        不过，如扫码后 token 才写入、旧实例持空配置）则重建，避免开关启用
        仍连旧空配置。
        """
        existing = self._adapters.get(platform)
        if existing is not None:
            if existing.is_connected or not getattr(existing, "_running", False):
                if existing.is_connected:
                    return existing
            # 未连接：校验当前配置是否仍有效；无效（如 token 后写入）则重建
            if not existing.is_connected:
                try:

                    d0 = catalog.get(platform)
                    if d0 is not None and d0.validate is not None:
                        ok0, _ = d0.validate()
                        if ok0 and existing._last_error:
                            # 配置已补齐：丢弃旧实例走重建（先停旧实例，防
                            # poll/listen task 泄漏导致同平台双收重发）
                            logger.info(f"[PlatformManager] {platform} 配置已更新，重建 adapter")
                            old = self._adapters.pop(platform, None)
                            if old is not None:
                                self._schedule_coro(self._stop_adapter_async(old))
                        else:
                            return existing
                    else:
                        return existing
                except Exception:
                    return existing

        d = catalog.get(platform)
        if d is None:
            logger.warning(f"[PlatformManager] {platform} 未注册，无法动态加载 adapter")
            return None
        if not d.check_requirements():
            logger.warning(f"[PlatformManager] {platform} 依赖不满足，跳过加载")
            return None
        try:
            adapter = d.adapter_factory()
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[PlatformManager] {platform} adapter 动态加载失败: {e}")
            return None
        if self._message_handler is not None:
            self._bind_receiver(platform, adapter)
        self._adapters[platform] = adapter
        logger.info(f"[PlatformManager] {platform} adapter 已动态加载（热注册自愈）")
        return adapter

    def get_adapter(self, platform: Any) -> Optional[BasePlatformAdapter]:
        """获取平台适配器（平台 id 一律 str，registry 键）。"""
        adapter = self._adapters.get(str(platform))
        expected = active_source.get()
        if expected and (adapter is not expected[0] or account_of(adapter) != expected[1]):
            return None
        if adapter is not None:
            return adapter
        # 兜底：调用方可能传入已实例化的 adapter 自身
        if isinstance(platform, BasePlatformAdapter):
            return platform
        return None

    @property
    def adapters(self) -> Dict[str, BasePlatformAdapter]:
        """所有适配器"""
        return self._adapters.copy()

    @property
    def session_manager(self) -> GatewaySessionManager:
        """会话管理器"""
        return self._session_manager

    def set_process_callback(
        self,
        process_message: Callable,
        send_message: Callable[[str, str, str, Any], SendResult],
    ) -> None:
        """设置消息处理回调"""
        self._message_handler = MessageHandler(
            session_manager=self._session_manager,
            process_message_callback=process_message,
            send_message_callback=send_message,
            hold_reload=self._hold_reload,
        )

        # 设置所有适配器的消息处理器
        for platform, adapter in self._adapters.items():
            self._bind_receiver(platform, adapter)

    def _bind_receiver(self, platform, adapter):
        async def receive(event):
            if self._adapters.get(platform) is not adapter or self._closing:
                accepted = event.metadata.pop("on_accepted", None)
                if callable(accepted):
                    accepted(False)
                return
            event.platform = platform
            self._last_received[platform] = (adapter, account_of(adapter), int(time()))
            await self._message_handler.handle(event, source=adapter)

        adapter.set_message_handler(receive)

    async def _recover(self, platform, adapter):
        account = account_of(adapter)
        try:
            for event, route, receipt in self._session_manager.recover(platform, account):
                if (
                    self._closing
                    or self._adapters.get(platform) is not adapter
                    or not adapter.is_connected
                    or account_of(adapter) != account
                ):
                    receipt.defer(route)
                    return
                try:
                    await self._message_handler.handle(event, source=adapter, restored=(route, receipt))
                except asyncio.CancelledError:
                    # recover 已弹出 backlog；即使 handler 尚未开始也要归还未认领收件。
                    receipt.defer(route)
                    raise
        except Exception as exc:
            logger.warning("[Gateway] {} 收件恢复失败 {}", platform, type(exc).__name__)

    def start_all(self) -> Dict[str, bool]:
        """
        启动所有启用的平台（同步，等待结果）

        Returns:
            启动结果: platform -> success
        """
        return self._run_coro(self._start_all_async())

    def start_all_async(self) -> None:
        """
        启动所有启用的平台（纯异步，不等待结果）

        避免 WebSocket 连接慢时卡住调用线程。
        """
        self._schedule_coro(self._start_all_async())

    def stop_all(self) -> None:
        """停止所有平台"""
        self._schedule_coro(self._stop_all_async())

    def shutdown(self, *, wait: bool = True) -> None:
        """立即撤销单例，旧循环负责完成已摘除和剩余平台的清理。"""
        global _manager_instance
        if _manager_instance is self:
            _manager_instance = None
        if not self._closing:
            self._closing = True
            self._running = False
            self.remove_adapters(list(self._adapters), wait=False)
            self._schedule_coro(self._finish_shutdown())
            if not wait and self._stops:
                # 退出应用也走服务撤销。让解释器给守护线程留出断开时间，不阻塞 Qt。
                threading.Thread(target=self._loop_thread.join, args=(15,), daemon=False, name="IM-shutdown").start()
        if wait and threading.current_thread() is not self._loop_thread:
            self._loop_thread.join(timeout=15)

    async def _finish_shutdown(self) -> None:
        try:
            if self._stops:
                await asyncio.gather(*(asyncio.wrap_future(f) for f in self._stops), return_exceptions=True)
        finally:
            asyncio.get_running_loop().stop()

    async def _start_all_async(self) -> Dict[str, bool]:
        """后台启动所有启用的平台（registry 驱动，无平台 if-elif）"""
        if self._closing:
            return {}
        if self._running:
            logger.warning("[PlatformManager] Already running")
            return {p: True for p in self._adapters}

        self._running = True
        # 首次握手可能包含长轮询，各平台互不等待。与动态注册共用启动路径。
        enabled = []
        for definition in catalog.list_platforms():
            try:
                if definition.is_enabled():
                    enabled.append(definition.platform_id)
            except Exception:
                logger.exception(f"[PlatformManager] 无法读取 {definition.platform_id} 启用状态")
        results = await asyncio.gather(*(self._start_platform_async(pid) for pid in enabled))
        self._notify_status()
        return dict(zip(enabled, results))

    async def _stop_all_async(self) -> None:
        """后台停止所有平台

        无条件 stop（不查 is_connected）：泄漏实例（_connected=False 但
        poll/listen task 仍活着）也必须走 stop 清理；base.stop 幂等。
        """
        if not self._running:
            return

        self._running = False

        for platform, adapter in list(self._adapters.items()):
            try:
                await self._cancel_connect(platform, adapter)
                await adapter.stop()
                logger.info(f"[PlatformManager] {platform} stopped")
            except Exception as e:
                logger.error(f"[PlatformManager] {platform} stop error: {e}", exc_info=True)

        self._notify_status()

    def start_platform(self, platform: Any) -> bool:
        """启动指定平台（同步，等待结果）"""
        return self._run_coro(self._start_platform_async(str(platform)))

    def start_platform_async(self, platform: Any) -> None:
        """启动指定平台（异步，不等待结果）"""
        self._schedule_coro(self._start_platform_async(str(platform)))

    def stop_platform(self, platform: Any) -> None:
        """停止指定平台"""
        self._schedule_coro(self._stop_platform_async(str(platform)))

    def restart_platform_async(self, platform: Any) -> None:
        """先断后连（同一事件循环内顺序执行，避免 stop/start 竞态）。"""
        pid = str(platform)

        async def _restart() -> None:
            # 长轮询探活期间重复点击重连会让刚成功的连接立刻被关闭。
            if pid in self._connecting:
                return
            await self._stop_platform_async(pid)
            await self._start_platform_async(pid)

        self._schedule_coro(_restart())

    def stop_plugin_platforms(self, plugin_name: str, wait: bool = False) -> None:
        """停止并移除某插件注册的全部 gateway 平台（卸载/热更新清理前置）

        1. 从 registry 查出 source=plugin:<name> 的 platform_id 列表（unregister 前查）
        2. 逐个停止连接（异步调度到后台事件循环，不阻塞调用线程）
        3. 立即从 _adapters 摘除实例引用，使其不再被消息路由命中

        Args:
            plugin_name: 插件名
            wait: True 时阻塞等待 stop 协程完成（调用方需要确保 SDK/依赖
                释放后再删文件时使用，如市场卸载/残留清理）；默认 False 保持
                热重载路径的非阻塞行为。
        """

        pids = catalog.get_platform_ids_by_source(f"plugin:{plugin_name}")
        self.remove_adapters(pids, wait=wait)

    def remove_adapters(self, pids, *, wait):
        futures = []
        for pid in pids:
            self._last_received.pop(pid, None)
            adapter = self._adapters.pop(pid, None)
            if adapter is not None:
                try:
                    # 无条件调度 stop（不再检查 is_connected）：历史 bug 泄漏实例
                    # _running/_connected=False 但连接线程还活着，is_connected 前置
                    # 检查会跳过 stop → 连接永久泄漏；stop 内部幂等（_running 防护
                    # + disconnect 幂等），对干净实例无副作用。
                    future = asyncio.run_coroutine_threadsafe(self._retire_adapter(pid, adapter), self._loop)
                    self._stops = [f for f in self._stops if not f.done()]
                    self._stops.append(future)
                    BasePlatformAdapter.track_disconnect(pid, future)
                    futures.append(future)
                except Exception as e:  # noqa: BLE001
                    logger.warning(f"[PlatformManager] stop {pid} 失败: {e}")
        if pids:
            logger.info(f"[PlatformManager] 已摘除并调度停止 {len(pids)} 个平台: {pids}")
        if wait:
            for fut in futures:
                try:
                    fut.result(timeout=8)
                except Exception as e:  # noqa: BLE001
                    logger.warning(f"[PlatformManager] 等待平台 stop 超时/失败: {e}")

    async def _cancel_connect(self, pid, adapter) -> None:
        # 第一次长轮询持有启停锁，等待上代断开的新连接也要响应用户的停用操作。
        pending = self._connecting.get(pid)
        if pending and pending[0] is adapter:
            pending[1].cancel()
            await asyncio.gather(pending[1], return_exceptions=True)

    async def _retire_adapter(self, pid, adapter) -> None:
        try:
            async with asyncio.timeout(10):
                await self._cancel_connect(pid, adapter)
                await self._stop_adapter_async(adapter)
        except TimeoutError:
            logger.warning(f"[PlatformManager] {pid} 断开超时")

    async def _stop_adapter_async(self, adapter: BasePlatformAdapter) -> None:
        """停止单个 adapter 实例（引用已捕获，不查 _adapters，避免 pop 竞态）

        无条件调 stop（不查 is_connected）：泄漏实例（_running=False 但连接/线程
        还活着）也必须走 stop 清理；base.stop 幂等，重复调用无害。
        """
        try:
            await adapter.stop()
        except Exception as e:  # noqa: BLE001
            logger.error(f"[PlatformManager] adapter stop error: {e}")
        self._notify_status()

    def rebuild_plugin_platforms(self, plugin_name: str, restart_if_running: bool = True) -> None:
        """用 registry 当前 def 重建某插件的 adapter（热更新后用新 adapter_factory）

        热重载路径在 stop_plugin_platforms + scan_now(unregister 旧/注册新) 之后调用：
        从 registry 读取最新 def（含新 adapter_factory），重建 adapter 实例放入
        _adapters；若此前整个 gateway 在运行且平台启用，则重新 start 使新代码生效。
        """

        pids = catalog.get_platform_ids_by_source(f"plugin:{plugin_name}")
        self.remove_adapters(pids, wait=False)
        for pid in pids:
            self.activate_platform(pid, restart_if_running)

        if pids:
            logger.info(f"[PlatformManager] 已重建插件 [{plugin_name}] 的 {len(pids)} 个平台: {pids}")

    def activate_platform(self, pid, restart_if_running=True):
        definition = catalog.get(pid)
        if definition is None or self._ensure_adapter(pid) is None:
            return
        if restart_if_running and self._running and definition.is_enabled():
            self.start_platform_async(pid)

    async def _start_platform_async(self, platform: str) -> bool:
        """同一适配器并发启动只等待一次握手，重载后的新实例独立启动。"""
        if self._closing:
            return False
        adapter = self._ensure_adapter(platform)
        if adapter is None:
            return False
        pending = self._connecting.get(platform)
        if pending and pending[0] is adapter:
            return await asyncio.shield(pending[1])
        if adapter.is_connected:
            return True

        async def connect():
            try:
                await BasePlatformAdapter.wait_for_disconnects(platform)
                definition = catalog.get(platform)
                if self._closing or definition is None or self._adapters.get(platform) is not adapter:
                    return False
                if definition.validate:
                    ok, error = definition.validate()
                    if not ok:
                        adapter._last_error = error or "平台配置无效"
                        return False
                if self._message_handler:
                    self._bind_receiver(platform, adapter)
                self._last_received.pop(platform, None)
                logger.info(f"[PlatformManager] 开始启动平台 {platform}")
                adapter._last_error = None
                async with asyncio.timeout(60):
                    success = await adapter.start()
                if not success:
                    adapter._last_error = adapter.last_error or "启动失败（详见网关日志）"
                elif self._message_handler and self._session_manager.receipts.backlog:
                    task = asyncio.create_task(self._recover(platform, adapter))
                    self._recoveries.add(task)
                    task.add_done_callback(self._recoveries.discard)
                return success
            except TimeoutError:
                adapter._last_error = "连接超时，请检查网络后重试"
            except Exception as exc:
                adapter._last_error = f"{type(exc).__name__}: {exc}"
                logger.exception(f"[PlatformManager] {platform} 启动失败")
            return False

        task = asyncio.create_task(connect())
        pending = self._connecting[platform] = (adapter, task, monotonic())
        try:
            return await task
        except asyncio.CancelledError:
            # 停用只取消子任务，不应连带取消其他平台的启动结果。
            if asyncio.current_task().cancelling():
                raise
            return False
        finally:
            if self._connecting.get(platform) is pending:
                self._connecting.pop(platform)
            self._notify_status()

    async def _stop_platform_async(self, platform: str) -> None:
        """在后台事件循环上停止平台

        无条件 stop（不查 is_connected）：泄漏实例（_connected=False 但
        poll/listen task 仍活着，如长轮询退避重试中）也必须走 stop 清理；
        base.stop 幂等，重复调用无害。与 stop_plugin_platforms 的修复对齐
        （历史同款 bug：is_connected 前置检查跳过 stop → 连接永久泄漏）。
        """
        adapter = self._adapters.get(platform)
        if adapter is not None:
            await self._cancel_connect(platform, adapter)
            await self._stop_adapter_async(adapter)
        else:
            self._notify_status()

    def get_status(self) -> Dict[str, Any]:
        """
        获取状态

        Returns:
            状态信息
        """
        platforms = {}

        # 启动列表 = registry（不再硬编码 7 项）

        all_platforms = [d.platform_id for d in catalog.list_platforms()]

        for platform in all_platforms:
            adapter = self._adapters.get(platform)
            d = catalog.get(platform)
            pending = self._connecting.get(platform)
            connecting = bool(pending and pending[0] is adapter and not pending[1].done())
            try:
                enabled = bool(d and d.is_enabled())
                error = adapter.last_error if adapter else None
            except Exception as exc:
                enabled, error = False, f"读取平台状态失败（{type(exc).__name__}）"
            valid, reason = None, ""
            if enabled and d and d.validate:
                try:
                    valid, reason = d.validate()
                except Exception:
                    valid, reason = False, "无法读取配置，请检查平台设置"
            received = self._last_received.get(platform)
            current = received and received[0] is adapter and received[1] == account_of(adapter)
            platforms[platform] = {
                "config_valid": valid,
                "config_error": reason if valid is False else "",
                "last_received": received[2] if current else None,
                "account_scoped": bool(account_of(adapter)),
                "enabled": enabled,
                "connecting": connecting,
                "connecting_seconds": int(monotonic() - pending[2]) if connecting else 0,
                "connected": adapter.is_connected if adapter else False,
                "error": error,
                "available": platform in self._adapters,
            }

        return {
            "running": self._running,
            "platforms": platforms,
            "session_count": self._session_manager.session_count,
            "data_dir": str(self._session_manager.data_dir),
            "environment": "安装版" if getattr(sys, "frozen", False) else "源码运行",
        }

    def get_sessions(self, platform: Optional[str] = None) -> List[GatewaySession]:
        """获取会话列表"""
        return [
            route for route in self._session_manager.list_sessions(platform)
            if account_of(self._adapters.get(route.platform)) == route.account_key
        ]

    def delete_session(self, session_id: str) -> bool:
        """删除会话"""
        return self._session_manager.delete_session(session_id)

    def on_status_change(self, callback: Callable[[Dict], None]) -> None:
        """注册状态变化回调"""
        self._status_callbacks.append(callback)

    def _notify_status(self) -> None:
        """通知状态变化"""
        if not self._status_callbacks or self._closing:
            return
        status = self.get_status()
        for callback in self._status_callbacks:
            try:
                callback(status)
            except Exception as e:
                logger.warning(f"[PlatformManager] Status callback error: {e}")


# 全局实例
_manager_instance: Optional[PlatformManager] = None


def create_platform_manager(
    process_message: Callable,
    send_message: Callable[[str, str, str, Any], SendResult],
    hold_reload: Optional[Callable] = None,
) -> PlatformManager:
    """
    创建或获取平台管理器（全局单例）

    Args:
        process_message: 处理消息回调
        send_message: 发送消息回调

    Returns:
        PlatformManager
    """
    global _manager_instance

    if _manager_instance is not None:
        return _manager_instance

    # 全局单例：平台配置由各插件自管，manager 不再持有配置
    _manager_instance = PlatformManager(
        process_message_callback=process_message,
        send_message_callback=send_message,
        hold_reload=hold_reload,
    )

    logger.info("[PlatformManager] Created singleton instance")

    return _manager_instance


def get_platform_manager() -> Optional[PlatformManager]:
    """获取全局平台管理器"""
    return _manager_instance
