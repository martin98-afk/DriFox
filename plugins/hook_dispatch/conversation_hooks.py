"""处理运行时指定的对话事件及策略。"""

from typing import Dict, List, Optional
import orjson as json
from loguru import logger


def _check_team_member(backend, session_id: str = "") -> bool:
    """有执行会话时只按该会话判断团队身份。"""
    from .dependencies import tools_team_members

    return tools_team_members.check_team_member(session_id or backend)


def _check_team_leader(backend, session_id: str = "") -> bool:
    """检查当前会话/窗口是否是团队 leader（与 _check_team_member 同口径：默认团队）

    Stop hook 用它跳过「回报告」指令：leader 的职责是收成员报告并汇总，
    再要求它 team_send_message 回报告只会自己发给自己。
    """
    try:
        from .dependencies import teams

        tm = teams()
        sid = str(session_id or "")
        if sid:
            if not tm.is_team_member(sid):
                return False
            run_id = tm.get_member_run_id(sid)
            return tm.get_leader_window_id(run_id=run_id or None) == sid
        window_id = getattr(backend, "_window_id", None)
        if not window_id:
            return False
        return bool(tm.is_team_member(window_id)) and tm.get_leader_window_id() == window_id
    except Exception:
        return False


def session_event(manager, policy_id, name, event, context) -> list[str]:
    """按插件会话显式选择的策略同步收集注入，未绑定时不继承主窗口策略。"""
    from .contracts.hook_policy import HookDecision
    from .registries.hook_policy_registry import HookPolicyRegistry

    if manager is None or not policy_id:
        return []
    policy = HookPolicyRegistry.get_instance().policies().get(policy_id)
    if policy is None or policy.should_trigger(event) != HookDecision.TRIGGER:
        return []
    results = manager.trigger_event(name, context=context, current_message="", trigger_async=False)
    return [r.output for r in results or () if getattr(r, "success", False) and getattr(r, "output", "")]


class ConversationHooks:
    _hook_policy_obj = None

    def _assistant_hook(
        self,
        event_name: str,
        current_messages: List[Dict],
        current_session_messages: List[Dict],
        extra_context: Dict = None,
    ) -> Optional[str]:
        """在 worker 线程中同步触发 hook 并将输出追加到消息流（只追加不删除）

        Args:
            event_name: hook 事件名（PreAssistantMessage/PostAssistantMessage/Stop 等）
            current_messages: 正在构建的 API 消息列表（in-place 追加）
            current_session_messages: 会话消息列表（in-place 追加）
            extra_context: 注入到 hook context 的额外字段

        Returns:
            block_reason: 如果 hook 决策为 BLOCK，返回提取出的 block 内容
                （来自 hookify 风格 JSON 的 reason/stopReason 字段，或 raw output）；
                否则返回 None。Stop hook 用此实现"强制续命"机制。
        """
        from .dependencies import session_io

        _make_hook_message = session_io.internal_make_hook_message

        # Hook 参与级别拦截：消息级事件（PreAssistantMessage/PostAssistantMessage/Stop）
        # 由 hook policy 插件决定（plugins/system-hook-policies/hook_policies/）。
        # 默认 AllHookPolicy 触发所有事件（兼容原 HookPolicy.ALL）；
        # 插件自建引擎可传 hook_policy=NONE 或 hook_policy_id="none"。
        from .contracts import hook_policy as hook_policy_api

        PostAssistantMessageEvent = hook_policy_api.PostAssistantMessageEvent
        PreAssistantMessageEvent = hook_policy_api.PreAssistantMessageEvent
        StopEvent = hook_policy_api.StopEvent

        try:
            worker_session_id = str(getattr(self, "session_id", "") or "")
        except RuntimeError:
            worker_session_id = ""
        backend_for_team = getattr(self.tool_resources, "_backend", None)

        def _team_check(checker, backend, session_id):
            try:
                return checker(backend, session_id) if session_id else checker(backend)
            except TypeError:
                # 兼容旧的测试替身和第三方 worker checker，它们只接收 backend。
                return checker(backend)

        is_team = _team_check(_check_team_member, backend_for_team, worker_session_id)

        # 提前计算 current_message_text：事件构造与后续 trigger_event 都依赖它，
        # 必须在事件构造（PreAssistantMessageEvent/PostAssistantMessageEvent）之前赋值，
        # 否则会因延迟绑定触发 UnboundLocalError。
        current_message_text = ""
        if event_name in ("PreAssistantMessage", "PostAssistantMessage"):
            for msg in reversed(current_session_messages):
                if msg.get("role") == "user":
                    from .dependencies import message_content_api

                    content_to_text = message_content_api.content_to_text

                    current_message_text = content_to_text(msg.get("content", ""))
                    break

        if event_name == "PreAssistantMessage":
            ev = PreAssistantMessageEvent(message=current_message_text or "", is_team_member=is_team)
        elif event_name == "PostAssistantMessage":
            ev = PostAssistantMessageEvent(message=current_message_text or "", is_team_member=is_team)
        elif event_name == "Stop":
            ev = StopEvent(
                reason=extra_context.get("reason", "completed") if extra_context else "completed",
                is_team_member=is_team,
            )
        else:
            ev = None
        if ev is not None and not self._should_run_hook(ev):
            return None

        try:
            backend = getattr(self.tool_resources, "_backend", None)
            if not backend or not backend.hook_manager:
                return None

            # 普通工具循环每步都会触发这两个事件。没有订阅时无需计算整份会话的用量快照。
            if event_name in ("PreAssistantMessage", "PostAssistantMessage"):
                has_rules = getattr(backend.hook_manager, "has_event_rules", None)
                if callable(has_rules) and has_rules(event_name) is False:
                    return None

            # 获取 session_id：优先本 worker 所属会话（并发下窗口当前会话可能是别的）
            _session_id = worker_session_id
            workdir = None
            get_workdir = getattr(backend, "get_session_workdir", None)
            if _session_id and callable(get_workdir):
                try:
                    workdir = get_workdir(_session_id)
                except Exception:
                    workdir = None
            if not _session_id:
                try:
                    _session = backend.get_current_session() if hasattr(backend, "get_current_session") else None
                    if _session:
                        _session_id = _session.session_id or ""
                except Exception:
                    pass
            if not workdir and not (_session_id and callable(get_workdir)) and backend.tool_resources:
                workdir = backend.tool_resources.get_workdir()
            if not workdir:
                import os as _os

                workdir = _os.getcwd()

            ctx = {
                "project_root": workdir,
                "session_id": _session_id,  # Claude Code 兼容字段
                # 本 worker 所属窗口：hook 内的 caps_for 无 ctx 时按活跃窗口解析
                # host，多窗口下会串窗（交接补写提示被发到用户正看着的那个窗口）。
                # hook 用该字段把 session.send 定向回自己。
                "window_id": str(getattr(backend, "_window_id", "") or ""),
                # 【新增】让 hook 能识别当前执行角色（与 SubAgentExecutor._build_hook_context 对齐）
                "current_role": "primary",
                "is_subagent_call": False,
                # 团队上下文：当前会话（回退窗口）是否是团队成员
                "is_team_member": _team_check(_check_team_member, backend, _session_id),
                # 团队 leader 标记：Stop hook 据此跳过「回报告」指令（leader 只汇总）
                "is_team_leader": _team_check(_check_team_leader, backend, _session_id),
            }

            # PreAssistantMessage / PostAssistantMessage：注入上下文使用量信息
            # 让 hook（如 system-handoff 的 auto_compact_trigger）能检测当前 token 占比
            # 与圆环同源（engine 快照口径），保证 hook 触发占比与显示一致
            if event_name in ("PreAssistantMessage", "PostAssistantMessage"):
                token_count, token_limit = self._hook_context_usage(backend, _session_id)
                ctx["token_count"] = token_count
                ctx["token_limit"] = token_limit
                if token_count > 0 and token_limit > 0:
                    ctx["token_ratio"] = token_count / token_limit
                else:
                    ctx["token_ratio"] = 0.0

            if extra_context:
                ctx.update(extra_context)

            # 🛡️ skip_finished_callback=True：本函数的 hook 输出已由下方 results
            # 循环直接注入消息列表（current_messages / current_session_messages），
            # 完成回调再经 backend.on_hook_finished 入队属于重复投递。
            # 旧实现改为事后按「队列长度差 + FIFO 头取」排出，无法区分 hook 自身
            # 入队与同期到达的外部消息：用户插话（_interject_entry）、TeamMail 等
            # 排在 hook 消息之前时被 get_nowait() 当作 hook 输出丢弃 → 消息进了 UI
            # 但 AI 永不响应（"stophook 执行期间发消息无反应"的根因）。
            # 现在从源头不再入队，无需任何事后排出。
            before_hook_count = len(current_messages)
            results = backend.hook_manager.trigger_event(
                event_name,
                context=ctx,
                current_message=current_message_text,
                trigger_async=False,
                skip_finished_callback=True,
            )

            # 收集所有 hook 结果中的 block reason（按 hook 顺序，最后一个覆盖前面的）
            block_reason: Optional[str] = None
            for r in results:
                # 只有标记为 add_to_context 的 hook 输出才注入消息列表
                # Stop 事件也使用正常的 hook 消息注入（不再依赖 block 决策来决定续命），
                # 通过检测是否有消息被注入到消息列表来决定是否继续工具迭代。
                if r.success and r.output and r.add_to_context:
                    msg = _make_hook_message(event_name, r.output, r.status_message)
                    current_messages.append(msg)

                    logger.debug(
                        f"[HookManager] Worker hook injected: {event_name}, message: {msg.get('content', '')[:100]}..."
                    )

                # 检查 BLOCK 决策（Claude Code Stop hook 强制续命机制）
                # HookDecision.BLOCK 来自 hook_manager.py，对应：
                #   - command hook exit code 2
                #   - JSON 输出 {"decision": "block", ...}
                # 仅 Stop 事件实际消费该决策；其他事件也透传，由调用方决定
                try:
                    from .core.hooks import hook_manager as hook_manager_api

                    HookDecision = hook_manager_api.HookDecision

                    if r.decision == HookDecision.BLOCK:
                        reason = self._extract_block_reason(r.output)
                        if reason:
                            block_reason = reason
                            logger.info(f"[HookManager] Worker hook BLOCK: {event_name} reason_len={len(reason)}")
                except ImportError:
                    pass

            if event_name == "Stop":
                logger.debug(
                    f"[HookManager] Stop session={_session_id[:8]} reason={ctx.get('reason', 'completed')} "
                    f"results={len(results)} injected={len(current_messages) - before_hook_count}"
                )
            return block_reason

        except Exception as e:
            logger.error(f"[HookManager] Worker hook exception: {event_name} - {e}")
            return None

    def _hook_context_usage(self, backend, session_id: str = "") -> tuple:
        """按 worker 会话计算 hook 用量（与圆环同源）。"""
        from .dependencies import usage_api

        snapshot_usage_for_hooks = usage_api.snapshot_usage_for_hooks

        session = backend.get_current_session(session_id or None) if backend else None
        return snapshot_usage_for_hooks(
            backend,
            session=session,
            llm_config=getattr(self, "llm_config", None),
        )

    @staticmethod
    def _extract_block_reason(output: str) -> Optional[str]:
        """从 hook 输出中提取 block reason（用于 Stop hook 强制续命）

        优先级（hookify 实际用法 → Claude Code 官方规范 → 兜底）：
        1. JSON `reason` 字段（hookify 默认）
        2. JSON `stopReason` 字段（Claude Code 官方）
        3. JSON `additionalContext` 字段
        4. raw output 兜底

        Args:
            output: hook 原始输出字符串

        Returns:
            提取出的 block reason，None 表示无可用内容
        """
        if not output or not output.strip():
            return None

        # 尝试解析 JSON
        try:
            data = json.loads(output)
            if isinstance(data, dict):
                # 优先级 1: hookify 风格
                if data.get("reason"):
                    return str(data["reason"])
                # 优先级 2: Claude Code 官方
                if data.get("stopReason"):
                    return str(data["stopReason"])
                # 优先级 3: additionalContext
                if data.get("additionalContext"):
                    return str(data["additionalContext"])
        except json.JSONDecodeError, TypeError, ValueError:
            pass

        # 优先级 4: raw output 兜底
        return output

    def _hook_policy_obj_resolve(self):
        """当前激活的 hook 触发策略对象（按 _hook_policy_id / _hook_policy 枚举解析）

        优先级：_hook_policy_id 显式 id > _hook_policy 枚举回落（ALL→"all" /
        TOOL_EVENTS_ONLY→"tool_only" / NONE→"none"）。Registry 未加载时回退到
        内置 AllHookPolicy（保持主对话 UI 行为零变化）。
        """
        if self._hook_policy_obj is not None:
            return self._hook_policy_obj
        try:
            from .registries import hook_policy_registry as hook_policy_registry_api

            HookPolicyRegistry = hook_policy_registry_api.HookPolicyRegistry
            from .contracts import hook_policy as hook_policy_api

            SCOPE_MAIN = hook_policy_api.SCOPE_MAIN
            HookDecision = hook_policy_api.HookDecision
            HookEvent = hook_policy_api.HookEvent

            registry = HookPolicyRegistry.get_instance()
            policy_id = self._hook_policy_id
            if policy_id is None:
                # 未指定 id：尊重当前主域激活（向后兼容用户切换策略）
                self._hook_policy_obj = registry.get_active(SCOPE_MAIN)
                return self._hook_policy_obj
            # 指定 id（如团队成员窗口 "team_member"）：按 id 直接定位策略对象，
            # 不调用 set_active —— 避免污染其他 scope（main）的激活状态。
            item = registry.policies().get(policy_id)
            self._hook_policy_obj = item if item is not None else registry.get_active(SCOPE_MAIN)
        except Exception as exc:
            logger.warning(f"[HookPolicy] resolve 异常，回退 AllHookPolicy: {exc!r}")
            from .contracts import hook_policy as hook_policy_api

            HookDecision = hook_policy_api.HookDecision
            HookEvent = hook_policy_api.HookEvent

            class _FallbackAll:
                id = "all"
                scope = "main"

                def should_trigger(self, event: HookEvent) -> HookDecision:
                    return HookDecision.TRIGGER

            self._hook_policy_obj = _FallbackAll()
        return self._hook_policy_obj

    def _should_run_hook(self, event) -> bool:
        """按 _hook_policy_obj 判定给定事件是否触发"""
        try:
            policy = self._hook_policy_obj_resolve()
            return policy.should_trigger(event).value == "trigger"
        except Exception:
            return True  # 异常保守放行


def interject(msg: Dict, resources, sid: str) -> List[Dict]:
    """插话消息消费时补触发用户消息 hook 链，返回最终注入的消息列表

    对齐正常发送路径（engine.py PreSendWorker）：UserPromptSubmit →
    PreUserMessage 的 add_to_context 输出作为 hook 消息注入在插话 user
    消息之前，PostUserMessage 仅感知事件（输出不注入，与正常路径语义
    一致）。异常兜底：hook 链失败时退化为直接注入插话消息，不影响消费
    主流程；skip_finished_callback=True（输出
    由返回值收集注入，不走 on_hook_finished 队列通道防重复投递）。

    消息上的 ``_interject_pending_ctx``（插话入队时从 session.metadata
    pop 出的 pending_command/pending_skill）在首行剥净后并入 PreUserMessage
    ctx：插话绕开 PreSendWorker，不并入则 inject_command_prompt hook
    输出为空（`/cmd`、`/skill` 提示词不注入）。剥净同时保证降级直注入
    路径不把传输键写进会话。
    """
    # 必须在任何降级 return 之前剥净：无 hook_manager 时消息直接原样注入。
    from .dependencies import session_reference_api

    ReferencedContext = session_reference_api.ReferencedContext
    reference_ids = session_reference_api.reference_ids

    pending_ctx = msg.pop("_interject_pending_ctx", None) or {}
    if refs := msg.get("_session_refs"):
        pending_ctx["pending_session_refs"] = reference_ids(refs)
        msg["_session_snapshots"] = {}
    import os

    from .dependencies import session_io

    _make_hook_message = session_io.internal_make_hook_message
    from .dependencies import message_content_api

    content_to_text = message_content_api.content_to_text

    backend = getattr(resources, "_backend", None)
    hook_mgr = getattr(backend, "hook_manager", None) if backend else None
    if hook_mgr is None:
        return [msg]

    content = msg.get("content", "")
    try:
        text = content if isinstance(content, str) else content_to_text(content)
    except Exception:
        text = str(content)

    def _base_ctx() -> Dict:
        session_id = str(sid or "")
        session = None
        try:
            if hasattr(backend, "get_current_session"):
                session = backend.get_current_session(session_id or None)
                if session and not session_id:
                    session_id = session.session_id or ""
        except Exception:
            session = None
        workdir = None
        get_workdir = getattr(backend, "get_session_workdir", None)
        if session_id and callable(get_workdir):
            try:
                workdir = get_workdir(session_id)
            except Exception:
                workdir = None
        elif backend.tool_resources:
            workdir = backend.tool_resources.get_workdir()
        if not workdir:
            workdir = os.getcwd()
        return {
            "project_root": workdir,
            "session_id": session_id,
            "message": text,
            "current_role": "primary",
            "is_subagent_call": False,
            "is_team_member": _check_team_member(backend, session_id),
        }

    out: List[Dict] = []
    try:
        # PreUserMessage 增强 ctx：worktree 建议（对齐 engine.py）
        pre_ctx = _base_ctx()
        try:
            pre_ctx.update(backend._build_worktree_context_dict(str(sid or "")) or {})
        except Exception as e:
            logger.debug(f"[Interject] PreUserMessage 增强 ctx 构建失败（降级基础 ctx）: {e}")
        if pending_ctx:
            pre_ctx.update(pending_ctx)

        for event_name, ctx in (("UserPromptSubmit", _base_ctx()), ("PreUserMessage", pre_ctx)):
            try:
                results = hook_mgr.trigger_event(
                    event_name,
                    context=ctx,
                    current_message=text,
                    trigger_async=False,
                    skip_finished_callback=True,
                )
                for r in results:
                    if r.success and r.output and r.add_to_context:
                        out.append(_make_hook_message(event_name, r.output, r.status_message))
                        if refs and event_name == "PreUserMessage" and isinstance(r.output, ReferencedContext):
                            msg["_session_snapshots"].update(r.output.snapshots)
            except Exception as e:
                logger.debug(f"[Interject] {event_name} hook 触发失败: {e}")
    except Exception as e:
        logger.debug(f"[Interject] 用户消息 hook 链触发异常（降级直注入）: {e}")

    out.append(msg)

    try:
        post_ctx = _base_ctx()
        if content != text:
            post_ctx["user_content"] = content
        hook_mgr.trigger_event(
            "PostUserMessage",
            context=post_ctx,
            current_message=text,
            trigger_async=False,
            skip_finished_callback=True,
        )
    except Exception as e:
        logger.debug(f"[Interject] PostUserMessage hook 触发失败: {e}")
    logger.info("[Interject] 已补触发用户消息 hook 链（UserPromptSubmit/PreUserMessage/PostUserMessage）")
    return out
