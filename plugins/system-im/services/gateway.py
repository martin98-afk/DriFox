# -*- coding: utf-8 -*-
"""应用级 IM 服务。平台收发由插件管理，对话按消息从能力池取得宿主会话。"""

from __future__ import annotations

import asyncio
import concurrent.futures
from contextvars import ContextVar
from typing import Any, Dict, Optional

from loguru import logger
from .core.platforms import platforms as catalog
from drifox_zero.sdk import delay_on_main, post_to_main

from .core.attachments import (
    _gw_str_platform,
)
from .core.interaction import build_answer_payload, format_question, parse_answer

from .core.commands import EXCLUDED_TOOLS, GUIDANCE, resolve
from .core.media import build_user_content
from .core.message_handler import account_of


def _pool():
    from drifox_zero.sdk import pool_for

    return pool_for(plugin="system-im", surface="ui")


# set_enabled 可同步发布配置变化，当前调用已负责启停，避免重复触发。
_switching = ContextVar("im_switching", default=None)


class GatewayService:
    """Gateway 应用级服务（单例，主线程创建）"""

    _instance: Optional["GatewayService"] = None

    @classmethod
    def get_instance(cls) -> "GatewayService":
        """获取全局单例（须在主线程首次调用；重复调用线程安全）"""
        if cls._instance is None:
            svc = cls()
            cls._instance = svc
        return cls._instance

    def __init__(self):
        if GatewayService._instance is not None:
            raise RuntimeError("GatewayService is singleton, use GatewayService.get_instance()")

        self._manager = None  # PlatformManager 单例
        self._initialized = False
        self._capabilities = None
        self._requests = {}  # 未完成的投递 → 本轮订阅清理函数
        # 待答提问：key=f"{platform}:{chat_id}" → {tool_call_id, questions, index, answers, timer}
        # Gateway 是纯文本通道，question 工具的按钮语义改成「发一条选项消息 + 等下一条回复」。
        self._pending_questions: Dict[tuple, Dict[str, Any]] = {}

        logger.info("[GatewayService] 已创建（应用级单例）")

    # ==================== 生命周期 ====================

    def ensure_started(self) -> None:
        """幂等启动：后台线程连接各平台"""
        if self._initialized:
            return
        try:
            from .core.manager import create_platform_manager

            async def process_message(
                session_id: str, text: str, platform: Any, chat_id: str, user_id: str, **kwargs
            ) -> str:
                return await self._process_message(session_id, text, platform, chat_id, user_id, **kwargs)

            async def send_message(platform: Any, chat_id: str, content: str, **kwargs) -> Any:
                return await self._send_message(platform, chat_id, content, **kwargs)

            hold_reload = self._capabilities.hold_reload if self._capabilities is not None else None
            self._manager = create_platform_manager(process_message, send_message, hold_reload)
            self._initialized = True
            logger.info("[GatewayService] PlatformManager 就绪")

            self._manager.start_all_async()
        except Exception as e:
            logger.exception(f"[GatewayService] 启动失败: {e}", exc_info=True)

    def sync_platforms(self) -> None:
        """运行时组件加载完成后，补启已启用但仍未连接的旧平台。"""
        if self._manager is None or not self._manager.get_status()["running"]:
            return
        try:
            for d in catalog.list_platforms():
                try:
                    if not d.is_enabled():
                        continue
                    adapter = self._manager.get_adapter(d.platform_id)
                    if adapter is not None and adapter.is_connected:
                        continue
                    logger.info(f"[GatewayService] sync: 补启平台 {d.platform_id}")
                    self._manager.start_platform_async(d.platform_id)
                except Exception as e:
                    logger.warning(f"[GatewayService] sync 平台 {d.platform_id} 失败: {e}")
        except Exception as e:
            logger.warning(f"[GatewayService] sync_platforms 失败: {e}")

    def stop(self) -> None:
        """停止平台连接，释放本插件的订阅与待答状态。"""
        self._disconnect_requests()
        if self._manager:
            try:
                self._manager.stop_all()
                logger.info("[GatewayService] 已停止")
            except Exception as e:
                logger.warning(f"[GatewayService] 停止失败: {e}")

    # ==================== 控制面（设置卡 / platform.control 能力） ====================

    def get_manager(self) -> Optional[Any]:
        """平台管理器（仅限插件内部使用）。"""
        return self._manager

    def _disconnect_requests(self):
        for key in list(self._pending_questions):
            self._clear_question_state(key)
        # 先撤销排队项，避免停止当前轮时立刻派发下一轮。
        for future, close in reversed(list(self._requests.items())):
            try:
                close()
            except PermissionError:
                # 插件撤权时宿主已在回收订阅，旧能力不能再调用。仍须关闭平台循环。
                logger.debug("[Gateway] 会话订阅已撤销")
            except Exception:
                logger.exception("[Gateway] 释放会话订阅失败")
            finally:
                if not future.done():
                    future.set_result("")
        self._requests.clear()

    def shutdown(self) -> None:
        """退出清理（幂等）。"""
        self._disconnect_requests()
        manager, self._manager = self._manager, None
        if manager is not None:
            try:
                manager.shutdown(wait=False)
            except Exception as e:  # noqa: BLE001 - 退出路径不抛
                logger.warning(f"[GatewayService] PlatformManager 关闭失败: {e}")
        self._initialized = False

    def start(self) -> bool:
        """启动（或重新连接）网关服务，返回 manager 是否就绪。

        与 ``ensure_started`` 的区别：那个是进程启动期的一次性初始化（内部已
        投递 start_all），本方法是用户可见的总开关——初始化过但已停下的服务
        要能重新连上。首次初始化时不重复投递，避免 "Already running" 噪音。
        """
        already_initialized = self._initialized
        self.ensure_started()
        manager = self._manager
        if manager is None:
            return False
        if not already_initialized:
            return True
        try:
            if not manager.get_status().get("running"):
                manager.start_all_async()
        except Exception as e:  # noqa: BLE001 - 状态查询失败按未运行处理
            logger.warning(f"[GatewayService] 启动平台失败: {e}")
            return False
        return True

    def legacy_controls(self):
        """旧扫码登录页使用的最小接口，不对外提供管理器和适配器。"""
        from types import SimpleNamespace

        if not self._manager:
            return None

        def forward(method):
            def call(*args, **kwargs):
                manager = self._manager
                if manager is not None:
                    return getattr(manager, method)(*args, **kwargs)
            return call

        return SimpleNamespace(
            get_status=self.get_status,
            start_platform_async=forward("start_platform_async"),
            stop_platform=forward("stop_platform"),
            rebuild_plugin_platforms=forward("rebuild_plugin_platforms"),
        )

    def control(self, action, platform_id="", enabled=True, *, plugin_name=""):
        name = str(action or "").lower()
        try:
            if name == "start":
                return {"ok": bool(self.start())}
            if name == "stop":
                self.stop()
                return {"ok": True}
            if name == "status":
                return {"ok": True, **(self.get_status() or {})}
            if name == "plugin_status":
                ids = catalog.get_platform_ids_by_source(f"plugin:{plugin_name}") if plugin_name else ()
                if not ids:
                    return {"ok": False}
                state = self.get_status()
                platforms = state.get("platforms") or {}
                return {
                    "ok": True,
                    "running": bool(state.get("running")),
                    "connected": all(bool(platforms.get(pid, {}).get("connected")) for pid in ids),
                }
            if name == "set_platform_enabled":
                return {"ok": bool(self.set_platform_enabled(platform_id, bool(enabled)))}
            if name == "restart_platform":
                self.restart_platform(platform_id)
                return {"ok": True}
        except Exception as e:  # noqa: BLE001 - 控制面失败以结果返回
            return {"ok": False, "error": str(e)}
        return {"ok": False, "error": f"未知动作: {action}"}

    def on_config_changed(self, payload):
        if not self._manager or not self._manager.get_status()["running"]:
            return
        name = payload.get("plugin_name", "")
        source = "plugin:" + name
        keys = payload.get("keys") or ()
        if keys and payload.get("key") != keys[0]:
            return
        for d in catalog.list_platforms():
            if d.source == source:
                # 凭据批量保存只重建一次。开关变化沿用原有启停流程。
                if keys and any(key != "enabled" for key in keys):
                    self._manager.rebuild_plugin_platforms(name, restart_if_running=True)
                    return
                if _switching.get() == d.platform_id:
                    continue
                if d.is_enabled():
                    self._manager.start_platform_async(d.platform_id)
                else:
                    self._manager.stop_platform(d.platform_id)

    def on_component_stopping(self, payload):
        if payload.get("component") == "gateways" and self._manager:
            self._manager.stop_plugin_platforms(payload["plugin_name"], wait=payload.get("wait", True))

    def on_component_ready(self, payload):
        if payload.get("component") == "gateways" and self._manager:
            self._manager.rebuild_plugin_platforms(payload["plugin_name"], restart_if_running=True)

    def register_platform(self, plugin_name, definition):
        return catalog.register(plugin_name, definition, self)

    def set_platform_enabled(self, platform_id: str, enabled: bool) -> bool:
        """切换单个平台的启用状态并即时连接/断开（写回平台插件自己的配置）。"""

        d = catalog.get(platform_id)
        if d is None:
            logger.warning(f"[GatewayService] 未注册平台: {platform_id}")
            return False
        if d.set_enabled is not None:
            token = _switching.set(platform_id)
            try:
                d.set_enabled(bool(enabled))
            except Exception as e:  # noqa: BLE001 - 配置写失败不拖垮开关
                logger.warning(f"[GatewayService] {platform_id} 启用状态写入失败: {e}")
                return False
            finally:
                _switching.reset(token)
        if self._manager is None or not self._manager.get_status().get("running"):
            return True
        try:
            if enabled:
                self._manager.start_platform_async(platform_id)
            else:
                self._manager.stop_platform(platform_id)
        except Exception as e:  # noqa: BLE001 - 单平台连接失败不拖垮 UI
            logger.warning(f"[GatewayService] {platform_id} 连接切换失败: {e}")
            return False
        return True

    def restart_platform(self, platform_id: str) -> None:
        """断开后重连单个平台（掉线自愈入口）。"""
        if self._manager is None:
            return
        try:
            self._manager.restart_platform_async(platform_id)
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[GatewayService] {platform_id} 重连失败: {e}")

    # ==================== 平台消息入口 ====================

    async def _process_message(
        self,
        session_id: str,
        text: str,
        platform: Any,
        chat_id: str,
        user_id: str,
        chat_type: str = "dm",
        message_id: str = "",
        **kwargs,
    ) -> str:
        """沿用平台线程建立的路由，避免重复计数或丢失群聊身份。"""
        _pid = _gw_str_platform(platform)
        logger.info("[Gateway] {} 接收消息，路由 {}，{} 字符", _pid, session_id[:8], len(text))

        # 每个请求一条事件队列。网络 I/O 只在平台线程串行执行，主线程不等开卡或收尾。
        loop = asyncio.get_running_loop()
        queue = asyncio.Queue()
        future = concurrent.futures.Future()
        def deliver_event(event):
            # 平台任务取消后，不再向无人消费的队列积累宿主流式事件。
            if not future.cancelled():
                loop.call_soon_threadsafe(queue.put_nowait, event)

        future.add_done_callback(lambda _: deliver_event(None))
        payload = {
            "text": text,
            "session_id": session_id,
            "chat_id": chat_id,
            "user_id": user_id,
            "chat_type": chat_type,
            "message_id": message_id,
            "receipt": kwargs.get("receipt"),
            "platform": _pid,
            "media_urls": list(kwargs.get("media_urls") or []),
            "media_types": list(kwargs.get("media_types") or []),
            "future": future,
            "progress": deliver_event,
        }
        post_to_main(lambda: self._on_gateway_input(payload))
        from .core.delivery import deliver

        try:
            return await deliver(self, platform, chat_id, queue, future, payload["receipt"])
        except asyncio.CancelledError:
            # 禁止刚取消的投递在主线程晚到后认领；已认领的宿主任务仍只执行一次。
            future.cancel()
            raise

    async def _send_message(self, platform: Any, chat_id: str, content: str, **kwargs) -> Any:
        from drifox_zero.sdk import SendResult

        adapter = self._manager.get_adapter(platform) if self._manager else None
        if adapter:
            try:
                return await adapter.send(chat_id, content)
            except Exception as e:
                logger.error("[Gateway] {} 发送异常 {}", platform, type(e).__name__)
                return SendResult(success=False, error="平台发送结果未确认")
        logger.warning(f"[Gateway] No adapter for platform {platform}")
        return SendResult(success=False, error="No adapter")

    def send_to_platform(self, platform: Any, chat_id: str, content: str, timeout: float = 30.0) -> Any:
        """同步向指定平台会话发送消息（供插件调用，任意线程安全）。

        与 `_send_message` 的区别：本方法是**公开的插件服务面**，
        在 PlatformManager 的持久事件循环上调度协程并等待结果，
        无需插件自行 import asyncio / 持有 manager 单例引用。

        Args:
            platform: 平台 id（str，如 "feishu"；registry 键）
            chat_id: 目标会话 id（gateway 会话的 chat_id）
            content: 消息文本
            timeout: 等待发送结果的秒数

        Returns:
            SendResult（success/error 字段可判定结果）。服务未就绪时
            返回 success=False 的 SendResult，不抛异常。
        """
        from drifox_zero.sdk import SendResult

        if self._manager is None:
            return SendResult(success=False, error="Gateway 未启动")

        async def _run() -> Any:
            return await self._send_message(platform, chat_id, content)

        try:
            loop = getattr(self._manager, "_loop", None)
            if loop is None or not loop.is_running():
                return SendResult(success=False, error="Gateway 事件循环未运行")
            if getattr(self._manager, "_loop_thread", None):
                import threading

                if threading.current_thread() is self._manager._loop_thread:
                    return SendResult(success=False, error="平台线程不能同步等待自身发送")
            future = asyncio.run_coroutine_threadsafe(_run(), loop)
            return future.result(timeout=timeout)
        except concurrent.futures.TimeoutError:
            logger.warning(f"[Gateway] send_to_platform 超时: {platform}:{chat_id}")
            return SendResult(success=False, error="发送超时")
        except Exception as e:
            logger.warning(f"[Gateway] send_to_platform 失败: {e}")
            return SendResult(success=False, error=str(e))

    def list_platform_sessions(self) -> list:
        """已知 gateway 会话列表（供插件选择投递目标）。

        返回 GatewaySession 对象列表；服务未就绪时返回空列表。
        """
        if self._manager is None:
            return []
        try:
            from copy import deepcopy

            return deepcopy(self._manager.get_sessions())
        except Exception as e:
            logger.warning(f"[Gateway] list_platform_sessions 失败: {e}")
            return []

    def list_platforms(self) -> list:
        """已注册通讯平台及其连接状态（供插件区分「没配平台」和「配了没会话」）。

        与会话列表无关：平台是连接通道，会话是入站消息产生的记录。
        平台已连接但从未收到消息时，会话列表为空而本列表非空。

        Returns:
            list[dict]，每项 {id, enabled, connected, available, error}；
            服务未就绪时返回空列表。
        """
        if self._manager is None:
            return []
        try:
            platforms = self._manager.get_status().get("platforms") or {}
            return [{"id": pid, **(info or {})} for pid, info in platforms.items()]
        except Exception as e:
            logger.warning(f"[Gateway] list_platforms 失败: {e}")
            return []

    async def _deliver_attachments(
        self,
        platform: Any,
        chat_id: str,
        image_paths: list,
        file_paths: list,
    ) -> int:
        """只统计平台确认成功的原生附件，失败时仅提示文件名。"""
        from pathlib import Path

        manager = self._manager
        adapter = manager.get_adapter(platform) if manager else None
        if adapter is None:
            return 0
        account = account_of(adapter)

        def live():
            return self._manager is manager and manager.get_adapter(platform) is adapter and account_of(adapter) == account

        sent = 0
        for paths, method, label in ((image_paths, "send_image", "图片"), (file_paths, "send_file", "文件")):
            for path in paths:
                if not live():
                    return sent
                try:
                    result = await getattr(adapter, method)(chat_id, path)
                    if result and result.success:
                        sent += 1
                        continue
                except Exception as exc:
                    logger.warning("[Gateway] {}发送异常 {}", label, type(exc).__name__)
                if not live():
                    return sent
                try:
                    await adapter.send(chat_id, f"📎 {label}未发送成功：{Path(path).name}")
                except Exception as exc:
                    logger.warning("[Gateway] 附件失败提示发送异常 {}", type(exc).__name__)
        return sent

    # ==================== 交互提问（IM 内作答） ====================

    _QUESTION_TIMEOUT_SEC = 300  # 超过这个时间没有回复，自动跳过（用户可能去忙别的了）

    def _question_key(self, platform: Any, chat_id: str, account: str = "") -> tuple:
        return _gw_str_platform(platform), chat_id, account

    def _on_question_asked(self, data: dict) -> None:
        """worker 发起 question → 发选项消息到平台，记下待答状态（主线程）。"""
        platform = data.get("platform")
        chat_id = str(data.get("chat_id") or "")
        payload = data.get("payload") or {}
        questions = list(payload.get("questions") or [])
        if not questions:
            return
        tool_call_id = str(payload.get("tool_call_id") or "")
        account = data.get("account", "")
        key = self._question_key(platform, chat_id, account)
        # 同一会话不应有两题并发（单 worker 串行）；旧状态残留时先作废，避免答错题
        self._clear_question_state(key)
        state = {
            "account": account,
            "source": data.get("source"),
            "answer": payload["answer"],
            "tool_call_id": tool_call_id,
            "questions": questions,
            "index": 0,
            "answers": [],
        }
        self._pending_questions[key] = state
        self._present_question(platform, chat_id, state)
        self._arm_question_timeout(key)

    def _present_question(self, platform: Any, chat_id: str, state: dict) -> None:
        """把当前这道题推到平台：优先原生提问卡，失败/不支持退回纯文本选项。"""
        _ev_loop = getattr(self._manager, "_loop", None) if self._manager else None
        if not _ev_loop:
            logger.warning("[Gateway] 提问消息无法发送：事件循环不可用")
            return
        questions = state["questions"]
        index = state["index"]
        text = format_question(questions, index, len(questions))
        coro = self._present_question_async(
            _gw_str_platform(platform), chat_id, questions[index], index, len(questions), text, state["account"],
            source=state.get("source")
        )
        try:
            asyncio.run_coroutine_threadsafe(coro, _ev_loop)
        except Exception as e:
            logger.error(f"[Gateway] 提问消息发送失败: {e}")

    async def _present_question_async(
        self,
        platform: Any,
        chat_id: str,
        question: dict,
        index: int,
        total: int,
        text: str,
        account: str = "",
        *,
        source=None,
    ) -> None:
        """原生提问卡优先；平台未实现或发送失败时退回文本选项消息。"""
        manager = self._manager
        adapter = manager.get_adapter(platform) if manager else None
        if adapter is None or account_of(adapter) != account or (source is not None and adapter is not source):
            return
        if adapter is not None and hasattr(adapter, "send_question"):
            try:
                result = await adapter.send_question(chat_id, question, index, total)
                if getattr(result, "success", False):
                    return
                logger.debug(
                    f"[Gateway] {platform} 提问卡未发送（{getattr(result, 'error', '')}），退文本"
                )
            except Exception as e:
                logger.warning(f"[Gateway] 提问卡发送异常，退文本: {e}")
        if self._manager is manager and manager.get_adapter(platform) is adapter and account_of(adapter) == account:
            await self._send_message(platform, chat_id, text)

    def _arm_question_timeout(self, key: tuple) -> None:
        """为待答提问装超时：到点没回复就按"跳过"收尾，避免 worker 永久阻塞。

        多题时会重复调用：旧 timer 必须先停，否则它到期会按旧 answer 列表提前收尾。
        """
        state = self._pending_questions.get(key)
        if state is None:
            return
        old = state.get("timer")
        if old is not None:
            old.cancel()
        timer = delay_on_main(self._QUESTION_TIMEOUT_SEC * 1000, lambda: self._on_question_timeout(key, timer))
        state["timer"] = timer

    def _on_question_timeout(self, key: tuple, timer) -> None:
        state = self._pending_questions.get(key)
        if state is None or state.get("timer") is not timer:
            return
        logger.warning("[Gateway] 提问超时未回答，按跳过处理")
        self._finish_question(key, state, skipped=True)

    def _consume_pending_question(self, platform: Any, chat_id: str, user_id: str, text: str, account="") -> bool:
        """把这条消息当作对未答提问的回复处理。

        Returns:
            True 表示已消费（调用方不要再走 AI 对话）。
        """
        key = self._question_key(platform, chat_id, account)
        state = self._pending_questions.get(key)
        if state is None:
            return False
        # 命令不当作答案：/stop 之类应正常生效，顺带作废待答状态
        if text.strip().startswith("/"):
            return False
        questions = state["questions"]
        index = state["index"]
        state["answers"].append(parse_answer(questions[index], text))
        state["index"] = index + 1
        if state["index"] < len(questions):
            # 还有下一题：先问完再一次性交给 worker
            self._present_question(platform, chat_id, state)
            self._arm_question_timeout(key)
            return True
        self._finish_question(key, state)
        return True

    def _finish_question(self, key: tuple, state: dict, skipped: bool = False) -> None:
        """收尾：拼答案回填 worker，清状态与定时器。"""
        self._pending_questions.pop(key, None)
        timer = state.get("timer")
        if timer is not None:
            timer.cancel()
        questions = state["questions"]
        answers = list(state["answers"])
        if skipped:
            while len(answers) < len(questions):
                answers.append(f"（用户 {self._QUESTION_TIMEOUT_SEC} 秒内未回答，已跳过）")
        payload = build_answer_payload(questions, answers)
        try:
            if not state["answer"](state["tool_call_id"], payload):
                logger.warning("[Gateway] 提问已结束，忽略迟到的答案")
        except Exception as e:
            logger.error(f"[Gateway] 提问答案回填失败: {e}")

    def _clear_question_state(self, key: tuple) -> None:
        state = self._pending_questions.pop(key, None)
        if state is None:
            return
        timer = state.get("timer")
        if timer is not None:
            timer.cancel()

    # ==================== 主线程消息处理 ====================

    def _on_gateway_input(self, data: dict):
        """主线程处理命令或提交后台会话，按请求接收宿主事件。"""
        text = data["text"]
        chat_id = data["chat_id"]
        user_id = data["user_id"]
        chat_type = data.get("chat_type") or "dm"
        message_id = data.get("message_id") or ""
        platform = data["platform"]
        future = data["future"]
        if future.cancelled():
            return
        media_urls = data.get("media_urls") or []
        media_types = data.get("media_types") or []
        # 命令响应是静态文本（/model 列表等），必须走 adapter.send 的命令卡片
        # 分支：流式卡片只有 markdown 元素，按钮与交互会丢
        is_command = text.lstrip().startswith("/")

        try:
            pool = self._capabilities if self._capabilities is not None else _pool()
            if pool is None or "session.background" not in pool or self._manager is None:
                if not future.done():
                    future.set_result("Gateway 当前不可用，请打开 DriFox 主窗口后重试。")
                return
            gw_platform = _gw_str_platform(platform)

            manager = self._manager.session_manager
            route = manager.get_session(data["session_id"])
            if route is None:
                raise ValueError("平台会话已失效")
            receipt = data.get("receipt")
            account = route.account_key
            if receipt and receipt.source is not None and (
                self._manager.get_adapter(gw_platform) is not receipt.source or account_of(receipt.source) != account
            ):
                receipt.defer(route)
                future.set_result("")
                return
            if future.cancelled():
                return
            if receipt and not receipt.dispatch(route):
                future.set_result("")
                return
            if (
                not is_command
                and (not receipt or receipt.expected_sid is None)
                and self._consume_pending_question(platform, chat_id, user_id, text, account)
            ):
                if not future.done():
                    future.set_result("")
                return

            # 群聊背景：群里未 @机器人 的消息也进了存档（插件侧写入），
            # 当前消息前拼一段最近群消息，让模型知道被叫住之前在聊什么。
            # 命令不注入，否则 "/model" 之类会被前綴打断。
            if chat_type == "group" and text.strip() and not text.lstrip().startswith("/"):
                try:
                    from .core.group_history import (
                        format_group_context,
                        get_group_history_store,
                    )

                    _rows = get_group_history_store().recent(
                        platform, chat_id, limit=20, exclude_message_id=message_id, account_key=account
                    )
                    _prefix = format_group_context(_rows)
                    if _prefix:
                        text = f"{_prefix}\n\n[当前消息]\n{text}"
                except Exception as e:
                    logger.debug(f"[Gateway] 群历史读取失败: {e}")

            # /stop 会同步结束当前轮和排队轮，普通消息只需一条命令回执。
            stopping = text.strip().lower().split(maxsplit=1)[:1] == ["/stop"]
            if stopping:
                self._stopping_route = route.session_id
            try:
                api, reply = resolve(pool, manager, route, text, receipt=data.get("receipt"))
            finally:
                if stopping:
                    self._stopping_route = None
            if reply is not None:
                if not future.done():
                    future.set_result(reply)
                return

            if data.get("receipt"):
                data["receipt"].begin(route.metadata["chat_session_id"])
            progress = data.get("progress")
            key = self._question_key(gw_platform, chat_id, account)

            def on_event(event):
                kind = event["type"]
                if receipt and kind in ("question_requested", "question_answered"):
                    try:
                        receipt.question(kind == "question_requested")
                    except ValueError:
                        logger.warning("[Gateway] 无法记录提问状态")
                if kind in ("run_started", "stream_chunk", "tool_started", "tool_finished"):
                    if progress:
                        progress(event)
                elif kind == "question_requested":
                    if progress:
                        progress({"type": kind})
                    post_to_main(lambda: self._on_question_asked({
                        "platform": gw_platform, "chat_id": chat_id, "account": account,
                        "source": receipt.source if receipt else None,
                        "payload": {"tool_call_id": event["call_id"], "questions": event["questions"],
                                    "answer": api["answer"]},
                    }))
                elif kind == "question_answered":
                    if progress:
                        progress({"type": kind})
                    post_to_main(lambda: self._clear_question_state(key))
                elif kind in ("run_finished", "run_stopped"):
                    logger.info(
                        "[Gateway] {} 路由 {} 收到 {}，成功={}",
                        gw_platform, route.session_id[:8], kind, bool(event.get("ok")),
                    )
                    self._requests.pop(future, None)
                    if not event.get("dropped"):
                        post_to_main(lambda: self._clear_question_state(key))
                    if not future.done():
                        stopped_here = kind == "run_stopped" and getattr(self, "_stopping_route", None) == route.session_id
                        future.set_result("" if stopped_here else event)

            def content_builder(vision):
                return build_user_content(text, media_urls, supports_vision=vision, kinds=media_types)

            try:
                close = api["send"](text, on_event, content_builder=content_builder if media_urls else None,
                                    guidance=GUIDANCE, excluded_tools=EXCLUDED_TOOLS)
                if not future.done():
                    self._requests[future] = close
            except Exception as exc:
                logger.exception("[Gateway] 提交后台会话失败")
                if not future.done():
                    future.set_result(f"❌ {exc}" if isinstance(exc, ValueError) else "❌ 后台会话启动失败。")

        except Exception as exc:
            logger.exception("[Gateway] 消息处理失败")
            if not future.done():
                future.set_result(f"❌ {exc}" if isinstance(exc, ValueError) else "❌ 会话不可用，请检查主窗口或新建会话。")

    # ==================== 状态 ====================

    def get_status(self) -> dict:
        if self._manager:
            return self._manager.get_status()
        return {"running": False, "platforms": {}}
