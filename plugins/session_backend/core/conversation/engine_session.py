# -*- coding: utf-8 -*-
"""EngineSession 实现 — 插件对话引擎的最通用同步驱动原语（EP3）。

契约：plugins/session_backend/contracts/engine_session.py（EngineSession Protocol）
注入：main_widget._build_ui_services()["create_engine_session"]

设计：不预设对话流程。turn() = 执行一轮 + 同步等待 + 防御复位，
其余（messages 构建策略/阶段化 tools/多轮循环协议/回调消费）全部留给插件。

收编插件（autoloop/chinese-chess）曾各自维护的样板：
1. 自建 ConversationCore（隔离 SessionManager，不污染主窗口会话）
2. threading.Event 同步 Adapter（等待 worker 完成，跨线程安全）
3. stale worker 复位防御（上轮竞态残留 is_streaming=True 且 worker 已销毁）
4. 会话初始化（ChatSession 注册进 SessionManager）
5. 空响应兜底恢复（finished 传空时从消息流恢复 assistant 文本）

hook 规范化：经 ConversationConfig.hook_policy 由引擎声明参与级别
（默认 NONE —— 插件循环不再被动触发全局 hooks）。
"""

import threading
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

from loguru import logger

from .config import ConversationConfig, HookPolicy, PermissionStrategy
from .core import ConversationCore
from .execution import SessionExecution

_RUNTIME_COMPONENTS = (
    "hook_policies",
    "loop_policies",
    "model_adapters",
    "serializers",
    "stream_sinks",
    "transports",
)


def _warm_runtime_components() -> None:
    """独立会话会固定注册表版本；桌面进程不再预热模型运行时组件，进入回合前按需补齐。"""
    try:
        from ...dependencies import extensions_components

        for component in _RUNTIME_COMPONENTS:
            extensions_components.warmup_component(component, wait_done=True)
    except Exception as e:  # noqa: BLE001 - 组件不可用时保留引擎原有告警与回退
        logger.warning(f"[EngineSession] 运行时组件预热失败：{e}")


@dataclass
class ChatResult:
    """turn() 结果（满足 ChatResultLike 契约）"""

    text: str = ""
    error: Optional[str] = None
    cancelled: bool = False
    timed_out: bool = False
    messages: List[Dict[str, Any]] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.error is None and not self.cancelled and not self.timed_out


class _SyncAdapter:
    """线程同步适配器 — threading.Event 等待 运行时 完成"""

    def __init__(self):
        self._done = threading.Event()
        self._response: str = ""
        self._error: Optional[str] = None

    def reset(self):
        self._response = ""
        self._error = None
        self._done.clear()

    def on_finished(self, response: str):
        self._response = response or ""
        self._done.set()

    def on_error(self, error: str):
        self._error = error
        self._done.set()

    def wait(self, timeout: float) -> bool:
        return self._done.wait(timeout=timeout)


# hook_policy / permission_strategy 字符串快速映射
_HOOK_POLICIES = {p.value: p for p in HookPolicy}

# HookPolicy 枚举 → HookPolicy 插件 id（供 worker 按 id 直接取策略对象）。
# ⚠️ 枚举值与插件 id 不同名：TOOL_EVENTS_ONLY="tool_events_only" 对应 id "tool_only"。
_HOOK_POLICY_IDS = {
    HookPolicy.ALL: "all",
    HookPolicy.TOOL_EVENTS_ONLY: "tool_only",
    HookPolicy.NONE: "none",
}


def _dedup_duplicate_system(history: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """[用户裁决 #33/#P2 修正] system 去重（规范化，非截断）。

    产品语义：system 仅会话开头一条（会话开始时缓存），会话内不会变化，
    不存在「中途换 system」场景 → 非首条 system 一律不入史（不再比对内容）。
    历史其余条目原序原样保留，永不因条数/字节被裁。
    """
    seen_first = False
    out: List[Dict[str, Any]] = []
    for m in history:
        if isinstance(m, dict) and m.get("role") == "system":
            if not seen_first:
                seen_first = True
                out.append(m)
                continue
            continue  # 非首条 system：一律忽略
        out.append(m)
    return out


class EngineSessionImpl:
    """EngineSession 契约实现（同步阻塞驱动原语）

    插件应在其后台线程调用 turn()；界面更新交给各自的前端适配器。
    """

    def __init__(
        self,
        engine_name: str,
        get_model_config: Callable[[], Dict[str, Any]],
        tool_resources: Any = None,
        agent_manager: Any = None,
        backend: Any = None,
        hook_policy: Any = HookPolicy.NONE,
        permission_strategy: Any = PermissionStrategy.AUTO_ALLOW,
        model_config_override: Optional[Dict[str, Any]] = None,
        hook_policy_id: Optional[str] = None,
        loop_policy_id: Optional[str] = None,
        agent_runtime: str = "",
    ):
        self.engine_name = engine_name
        self._is_cancelled = False
        self._history: List[Dict[str, Any]] = []
        # [用户裁决 #33] 历史不做任何按条数/字节截断，全量发送，超模型窗口由
        # provider API 报错（用户明确接受）。仅保留 system 去重（规范化，
        # 非 #33 撤销范围）。

        # 模型配置覆盖：插件可强制关思考/降温度等（如象棋插件关掉 reasoning 提速）。
        # 实时包裹 get_model_config，保留「模型切换后即时生效」语义，仅在顶层叠加。
        if model_config_override:
            base_get = get_model_config
            override = dict(model_config_override)
            get_model_config = lambda: {**base_get(), **override}
        self._get_model_config = get_model_config

        if isinstance(hook_policy, str):
            hook_policy = _HOOK_POLICIES.get(hook_policy, HookPolicy.NONE)
        # 绑定本次引擎选定的 Hook 策略，避免让后台会话继承桌面策略。
        if hook_policy_id is None and isinstance(hook_policy, HookPolicy):
            hook_policy_id = _HOOK_POLICY_IDS.get(hook_policy)
        # 存翻译后的显式 id（SessionStart 预对话事件判定复用）
        self._hook_policy_id = hook_policy_id
        self._hook_backend = backend
        if isinstance(permission_strategy, str):
            permission_strategy = PermissionStrategy(permission_strategy)

        _warm_runtime_components()

        # 隔离的 ConversationCore：独立 SessionManager，不污染主窗口会话
        self._core = ConversationCore.create(
            get_model_config=get_model_config,
            agent_manager=agent_manager,
            backend=backend,
        )
        config = ConversationConfig(
            permission_strategy=permission_strategy,
            hook_policy=hook_policy,
            hook_policy_id=hook_policy_id,
            loop_policy_id=loop_policy_id,
        )
        # 与主对话一样兼容热更新前的 dataclass 构造函数。插件会话不进入用户学习库。
        config.isolated_runtime = True
        config.agent_runtime = agent_runtime
        self._executor = SessionExecution(
            core=self._core,
            config=config,
            tool_resources=tool_resources,
            agent_manager=agent_manager,
        )
        self._adapter = _SyncAdapter()
        self._round_messages: List[Dict[str, Any]] = []

        # 会话初始化（executor.execute 依赖 current session）
        sm = self._core.session_manager
        if not sm.get_current_session():
            from .chat_session import ChatSession

            session = ChatSession(name=f"plugin:{engine_name}")
            sm.sessions.append(session)
            sm.current_index = 0
            sm._touch_session(session.session_id)

        # SessionStart 预对话事件（此前插件引擎无此触发点，UI 主对话专属）
        self._session_start_injections: List[str] = []
        self._trigger_session_start_hook()
        # [E8-H] SessionStart + BuildSystemPrompt 合并注入缓存（照 builder.py 的
        # session.system_prompt 形态）。主对话同产品语义：BuildSystemPrompt 产物
        # 会话内不变（builder 缓存 + system 去重注释双证）；实例生命周期即会话
        # 生命周期（cron/gateway 每任务新建），会话重建自然失效；agent/技能/
        # 项目笔记热变可调 invalidate_prompt_injections() 显式失效。
        self._prewarm_injections_cache: Optional[List[str]] = None

    # ========== 逃生舱（公开完整对话执行栈） ==========

    @property
    def core(self) -> ConversationCore:
        return self._core

    @property
    def executor(self) -> SessionExecution:
        return self._executor

    @property
    def history(self) -> List[Dict[str, Any]]:
        return self._history

    # ========== 契约方法 ==========

    def turn(
        self,
        messages: Optional[List[Dict[str, Any]]] = None,
        *,
        system: Optional[str] = None,
        user: Optional[str] = None,
        tools: Optional[List[Dict[str, Any]]] = None,
        callbacks: Optional[Dict[str, Callable]] = None,
        timeout: float = 300.0,
        auto_history: bool = False,
    ) -> ChatResult:
        """执行一轮对话（阻塞）。见 contracts/engine_session.py 契约文档。"""
        from ...dependencies import hook_policy_api
        PostUserMessageEvent = hook_policy_api.PostUserMessageEvent
        PreUserMessageEvent = hook_policy_api.PreUserMessageEvent

        msgs = list(messages) if messages else []
        if not msgs:
            if not user:
                return ChatResult(error="turn() 需要 messages 或 user 参数")
            if system:
                msgs.append({"role": "system", "content": system})
            msgs.append({"role": "user", "content": user})
        if auto_history:
            msgs = self._history + msgs

        # 引擎 hook 事件统一拼接：SessionStart（会话初始化时触发，缓存）+
        # BuildSystemPrompt（缓存，首次构建后复用）→ 拼进 system；
        # PreUserMessage（含本轮 user 消息）每轮实时触发。
        # cron 等插件对话不读 session.messages，注入必须进 prompt 才对 LLM 生效
        injections = self._get_prewarm_injections()
        if user:
            injections.extend(
                self._trigger_engine_hook(
                    "PreUserMessage",
                    PreUserMessageEvent(message=user),
                    {"message": user},
                )
            )
        if injections:
            extra = "\n\n".join(injections)
            sys_idx = next((i for i, m in enumerate(msgs) if m.get("role") == "system"), None)
            if sys_idx is not None:
                msgs[sys_idx]["content"] = ((msgs[sys_idx].get("content") or "") + "\n\n" + extra)
            else:
                msgs.insert(0, {"role": "system", "content": extra})

        self._is_cancelled = False
        self._adapter.reset()
        self._round_messages = []

        self._reset_stale_streaming()

        # 回调合并：finished/error 由会话持有（同步等待必需），其余全量透传
        wrapped: Dict[str, Callable] = dict(callbacks or {})
        wrapped["finished"] = self._adapter.on_finished
        wrapped["error"] = self._adapter.on_error
        wrapped["messages_updated"] = self._on_messages_updated

        llm_config = self._get_model_config() if self._get_model_config else {}
        started = self._executor.execute(
            messages=msgs,
            llm_config=llm_config,
            tools=tools or [],
            callbacks=wrapped,
            direct_signals=True,  # 本方法运行在调用方线程（常为插件后台线程），必须直连才能收到完成信号
        )
        if not started:
            return ChatResult(error=self._adapter._error or "运行时启动失败（可能上轮仍在运行）")

        done = self._adapter.wait(timeout)
        if not done:
            # 超时：非阻塞取消，让 turn() 尽快返回
            self.cancel()
            if auto_history:
                self._commit_history(msgs)
            return ChatResult(
                timed_out=True,
                messages=self._round_messages,
                error=f"turn() 超时（{timeout}s），已取消",
            )

        if auto_history:
            self._commit_history(msgs)

        if self._is_cancelled:
            return ChatResult(cancelled=True, messages=self._round_messages)

        # PostUserMessage：任务 prompt 已消费完一轮（输出不注入——本轮请求已发出，
        # 触发仅为让 hook 感知事件；结束语义另有 Stop）
        if user:
            self._trigger_engine_hook(
                "PostUserMessage",
                PostUserMessageEvent(message=user),
                {"message": user},
            )

        err = self._adapter._error
        if err:
            return ChatResult(error=err, messages=self._round_messages)

        # 兜底：finished 传空但消息流有 assistant 内容（收编 autoloop 防御）
        text = self._adapter._response
        if not text:
            for msg in reversed(self._round_messages):
                if msg.get("role") == "assistant":
                    content = msg.get("content", "")
                    if isinstance(content, list):
                        content = "".join(
                            b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text"
                        )
                    if content:
                        text = content
                        break

        return ChatResult(text=text or "", messages=self._round_messages)

    def _hook_context_base(self) -> Dict[str, Any]:
        """引擎 hook 事件 context 公共字段"""
        ctx: Dict[str, Any] = {
            "engine_name": self.engine_name,
            "project_root": "",
            "agent_name": "",
        }
        try:
            te = getattr(self._executor, "_tool_resources", None)
            get_workdir = getattr(te, "get_workdir", None)
            if callable(get_workdir):
                ctx["project_root"] = get_workdir() or ""
        except Exception:
            pass
        return ctx

    def _get_prewarm_injections(self) -> List[str]:
        """[E8-H] SessionStart + BuildSystemPrompt 注入缓存读径。

        首次调用构建并缓存，后续 turn 直接复用（跳过 BuildSystemPrompt hook 链）。
        PreUserMessage 不入缓存（含本轮 user 消息，必须实时）。返回防御性拷贝——
        turn() 会对返回值 extend 拼接，不得污染缓存本体。
        """
        if self._prewarm_injections_cache is None:
            from ...dependencies import hook_policy_api
            BuildSystemPromptEvent = hook_policy_api.BuildSystemPromptEvent

            bsp = self._trigger_engine_hook("BuildSystemPrompt", BuildSystemPromptEvent())
            self._prewarm_injections_cache = list(self._session_start_injections) + bsp
        return list(self._prewarm_injections_cache)

    def invalidate_prompt_injections(self) -> None:
        """[E8-H] 显式失效提示词注入缓存。

        agent 切换/技能变化/项目笔记（AGENTS.md）编辑等热变场景由插件侧调用；
        不确定是否受影响时调用无害（下次 turn 重算，开销 = 原每轮成本）。
        """
        self._prewarm_injections_cache = None

    def _trigger_engine_hook(self, event_name: str, event, ctx_extra: Dict[str, Any] = None) -> List[str]:
        """交给 Hook 插件处理会话事件，收集本次请求的提示词片段。"""
        from ...dependencies import conversation_hooks

        try:
            ctx = self._hook_context_base()
            if ctx_extra:
                ctx.update(ctx_extra)
            return conversation_hooks.session_event(
                getattr(self._hook_backend, "hook_manager", None), self._hook_policy_id, event_name, event, ctx
            )
        except Exception as e:
            logger.warning(f"[EngineSession:{self.engine_name}] {event_name} 触发失败（忽略）: {e}")
            return []

    def _trigger_session_start_hook(self):
        """会话初始化后触发 SessionStart 预对话事件（按引擎 hook policy 判定）

        UI 主对话由 backend.create_session 触发；插件引擎此前无该触发点，
        SessionStart 类 hook 对插件循环永远不生效。此处补齐。
        """
        from ...dependencies import hook_policy_api
        SessionStartEvent = hook_policy_api.SessionStartEvent

        outs = self._trigger_engine_hook(
            "SessionStart", SessionStartEvent(state="startup"), {"state": "startup"}
        )
        if outs:
            self._session_start_injections = outs

    def cancel(self) -> None:
        """非阻塞取消当前 turn()"""
        self._is_cancelled = True
        self._executor.cancel_worker()

    def cleanup(self) -> None:
        """释放执行器资源"""
        try:
            self._executor.cleanup()
        except Exception as e:
            logger.warning(f"[EngineSession:{self.engine_name}] cleanup: {e}")

    def _commit_history(self, msgs: List[Dict[str, Any]]) -> None:
        """auto_history 提交：完整累积 + system 去重（规范化）。

        正常完成与超时取消两条路径共用。历史永不因条数被裁（用户裁决 #33）。
        system 去重口径（用户裁决 #33/#P2）：产品语义下 system 仅会话开头
        一条且会话内不变，「中途换 system」场景不存在 → 非首条 system 一律
        不入史（不比对内容），防多数 API 对多条 system 报错/行为未定义；
        历史其余条目原序原样保留。
        """
        history = list(msgs) + list(self._round_messages)
        self._history = _dedup_duplicate_system(history)

    def _on_messages_updated(self, messages: List[Dict[str, Any]]):
        """收集本轮完整消息流（含工具调用轮次）"""
        self._round_messages = list(messages or [])

    def _reset_stale_streaming(self):
        """复位残留的流式状态（上轮 worker 线程已结束但 is_streaming 仍 True）

        完成通知尚未送达时，以执行线程是否退出为准。
        """
        if not self._executor.is_streaming:
            return
        stale = self._executor.get_current_worker()
        if not self._alive_worker(stale):
            self._executor._is_streaming = False
            self._executor._current_worker = None
            try:
                self._executor._finalize_worker_cleanup(stale)
            except Exception as e:
                logger.debug(f"[EngineSession:{self.engine_name}] 残留 worker 回收失败（忽略）: {e}")
            logger.info(f"[EngineSession:{self.engine_name}] 复位残留流式状态（worker 线程已结束）")

    @staticmethod
    def _alive_worker(w) -> bool:
        """直接查询运行状态，兼容已释放的外部执行器。"""
        if w is None:
            return False
        try:
            return bool(w.isRunning())
        except RuntimeError:
            return False
