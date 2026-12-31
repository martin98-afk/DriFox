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
        self._want_running = False
        self._stopping = None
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

        self._hold_reload = hold_reload
        self._message_handler: Optional[MessageHandler] = None
        self._status_callbacks: List[Callable] = []
        try:
            if process_message_callback and send_message_callback:
                self.set_process_callback(process_message_callback, send_message_callback)
            self._load_adapters()
        except Exception:
            # 平台目录不可用时，未发布的实例仍须关闭线程和路由数据库。
            self.shutdown()
            raise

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
        if threading.current_thread() is self._loop_thread:
            coro.close()
            logger.error("[PlatformManager] 平台线程不能同步等待自身任务")
            return False
        future = self._schedule_coro(coro)
        if future is None:
            return False
        try:
            return future.result(timeout=30)
        except TimeoutError:
            logger.error("[PlatformManager] Coroutine timeout")
            return False

    def _schedule_coro(self, coro):
        """循环已停或在投递途中关闭时，释放尚未提交的协程。"""
        loop = self._loop
        if loop is not None and loop.is_running():
            try:
                return asyncio.run_coroutine_threadsafe(coro, loop)
            except RuntimeError:
                pass
        coro.close()
        logger.error("[PlatformManager] 后台事件循环不可用，任务丢弃")
        return None

    def _load_adapters(self) -> None:
        for definition in catalog.list_platforms():
            adapter = self._new_adapter(definition)
            if adapter is not None:
                self._adapters[definition.platform_id] = adapter

    @staticmethod
    def _new_adapter(definition):
        try:
            if definition.check_requirements():
                return definition.adapter_factory()
            logger.info("[PlatformManager] {} 依赖不满足，跳过加载", definition.display_name)
        except Exception as exc:
            logger.warning("[PlatformManager] {} 插件加载失败: {}", definition.display_name, exc)
        return None

    def _ensure_adapter(self, platform: str) -> Optional[BasePlatformAdapter]:
        """热注册时按需加载；失效的配置补齐后，先断开旧轮询再允许新实例连接。"""
        existing = self._adapters.get(platform)
        if existing is not None and (existing.is_connected or not getattr(existing, "_last_error", None)):
            return existing
        d = catalog.get(platform)
        if existing is not None:
            try:
                if d is None or d.validate is None or not d.validate()[0]:
                    return existing
            except Exception:
                return existing
            self.remove_adapters([platform], wait=False)

        if d is None:
            logger.warning(f"[PlatformManager] {platform} 未注册，无法动态加载 adapter")
            return None
        adapter = self._new_adapter(d)
        if adapter is None:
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
    def running(self) -> bool:
        """供服务控制面读取开关，不触发所有适配器的配置校验。"""
        return self._running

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
        self._want_running = True
        if self._stopping is not None:
            await self._stopping.wait()
        if self._closing or not self._want_running:
            return {}
        if self._running:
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
        results = await asyncio.gather(*(self._start_platform_async(pid, while_running=True) for pid in enabled))
        self._notify_status()
        return dict(zip(enabled, results))

    async def _stop_all_async(self) -> None:
        """停用时等待旧轮询结束。断开中再次切换时，以最后一次请求为准。"""
        self._want_running = False
        # 单独登录或手动启动的平台也要断开，仅合并正在进行的停用。
        if not self._running and self._stopping is not None:
            return
        self._running = False
        self._stopping = asyncio.Event()
        try:
            # 固定实例快照，各平台独立断开，不让一个慢轮询挡住其余平台。
            await asyncio.gather(
                *(self._stop_adapter_async(pid, adapter) for pid, adapter in self.adapters.items()),
                return_exceptions=True,
            )
        finally:
            self._stopping.set()
            self._stopping = None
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
            adapter = self._adapters.pop(pid, None)
            if adapter is not None:
                try:
                    # 未连接的实例也可能仍在轮询。和热重载共用同平台的断开屏障。
                    future = self._schedule_coro(self._retire_adapter(pid, adapter))
                    if future is None:
                        continue
                    self._last_received.pop(pid, None)
                    self._stops = [f for f in self._stops if not f.done()]
                    self._stops.append(future)
                    BasePlatformAdapter.track_disconnect(pid, future)
                    futures.append(future)
                except Exception as e:  # noqa: BLE001
                    logger.warning(f"[PlatformManager] stop {pid} 失败: {e}")
        if pids:
            logger.info(f"[PlatformManager] 已摘除并调度停止 {len(pids)} 个平台: {pids}")
        if wait and threading.current_thread() is not self._loop_thread:
            for fut in futures:
                try:
                    fut.result(timeout=8)
                except Exception as e:  # noqa: BLE001
                    logger.warning(f"[PlatformManager] 等待平台 stop 超时/失败: {e}")

    async def _retire_adapter(self, pid, adapter) -> None:
        try:
            async with asyncio.timeout(10):
                await self._stop_adapter_async(pid, adapter)
        except TimeoutError:
            logger.warning(f"[PlatformManager] {pid} 断开超时")
        self._notify_status()

    async def _stop_adapter_async(self, pid, adapter: BasePlatformAdapter) -> None:
        """只取消同一实例的握手。断线重试中的适配器也要停止轮询。"""
        pending = self._connecting.get(pid)
        if pending and pending[0] is adapter:
            pending[1].cancel()
            await asyncio.gather(pending[1], return_exceptions=True)
        try:
            await adapter.stop()
        except Exception as exc:
            logger.error("[PlatformManager] {} 断开失败: {}", pid, exc)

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

    async def _start_platform_async(self, platform: str, *, while_running: bool = False) -> bool:
        """同一适配器并发启动只等待一次握手，重载后的新实例独立启动。"""
        if self._closing or (while_running and not self._running):
            return False
        adapter = self._ensure_adapter(platform)
        if adapter is None:
            return False
        pending = self._connecting.get(platform)
        if pending and pending[0] is adapter:
            return await self._handshake_result(asyncio.shield(pending[1]))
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
            return await self._handshake_result(task)
        finally:
            if self._connecting.get(platform) is pending:
                self._connecting.pop(platform)
            self._notify_status()

    @staticmethod
    async def _handshake_result(task):
        try:
            return await task
        except asyncio.CancelledError:
            # 停用平台时所有握手等待者都应收到 False，保留调用方自己的取消。
            if asyncio.current_task().cancelling():
                raise
            return False

    async def _stop_platform_async(self, platform: str) -> None:
        adapter = self._adapters.get(platform)
        if adapter is not None:
            await self._stop_adapter_async(platform, adapter)
        self._notify_status()

    def get_status(self) -> Dict[str, Any]:
        """从同一份平台注册快照读取连接状态。"""
        platforms = {}
        for d in catalog.list_platforms():
            platform = d.platform_id
            adapter = self._adapters.get(platform)
            pending = self._connecting.get(platform)
            connecting = bool(pending and pending[0] is adapter and not pending[1].done())
            try:
                enabled = bool(d.is_enabled())
                error = adapter.last_error if adapter else None
            except Exception as exc:
                enabled, error = False, f"读取平台状态失败（{type(exc).__name__}）"
            valid, reason = None, ""
            if enabled and d.validate:
                try:
                    valid, reason = d.validate()
                except Exception:
                    valid, reason = False, "无法读取配置，请检查平台设置"
            received = self._last_received.get(platform)
            account = account_of(adapter)
            current = received and received[0] is adapter and received[1] == account
            platforms[platform] = {
                "config_valid": valid,
                "config_error": reason if valid is False else "",
                "last_received": received[2] if current else None,
                "account_scoped": bool(account),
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
