"""消费一次由运行时发起的 Hook 请求，不执行工具。"""

import json as _json
import os
from typing import Dict, List, Optional
import orjson
from loguru import logger
from .core.hooks import hook_manager as hook_events
from .dependencies import engine_messages, tools_results, tool_names

ToolNameMapper = tool_names.ToolNameMapper
ToolResult = tools_results.ToolResult


def _has_tool_hooks(manager, event: str) -> bool:
    """按事件实时判断。旧宿主未提供查询方法时仍完整执行钩子。"""
    if not manager:
        return False
    check = getattr(manager, "has_event_rules", None)
    return not callable(check) or check(event) is not False


def _hook_tool_input(args: dict, *, pre: bool) -> dict:
    """为 Hook 单独补全字段别名，保留实际执行和记录使用的原参数。"""
    normalized = dict(args)
    aliases = [("newString", "new_string"), ("oldString", "old_string"), ("path", "file_path"), ("file", "file_path")]
    if pre:
        aliases.append(("content", "tool_input_content"))
    for source, target in aliases:
        if source in normalized:
            normalized.setdefault(target, normalized[source])
        elif target in normalized:
            normalized[source] = normalized[target]
    for key in ("edits", "corrections"):
        items = args.get(key)
        if not isinstance(items, list):
            continue
        copied = [dict(item) if isinstance(item, dict) else item for item in items]
        for item in copied:
            if isinstance(item, dict):
                if "newString" in item:
                    item.setdefault("new_string", item["newString"])
                if "oldString" in item:
                    item.setdefault("old_string", item["oldString"])
        normalized[key] = copied
    return normalized


class ToolHooks:
    def __init__(self, resources):
        self._backend = getattr(resources, "_backend", None)
        self._session_id = getattr(resources, "_session_id", None)
        self._resources = resources

    def _resolve_session_workdir(self, sid):
        return self._resources._resolve_session_workdir(sid)

    def _check_team_member(self, sid):
        return self._resources._check_team_member(sid)

    def _get_context_usage_info(self, session_id: str = "") -> tuple:
        """获取当前会话的 token 使用量和上下文限制

        与上下文圆环同源（backend.get_context_usage_snapshot）：API 精确
        prompt_tokens 优先 + 工具结果截断投影 + tools schema + 预算分母，
        保证 auto-compact hook 的触发占比与圆环显示一致。
        修复：旧口径 count_messages_tokens(session.messages) 对超长工具结果
        不截断、不含 tools/system，重度工具会话下估算可达实际 2~3 倍，
        导致圆环显示 50% 时 hook 已判 80%+ 提前触发。

        Returns:
            (token_count, token_limit):
                token_count: 当前对话已占用的 token 数（与圆环同口径）
                token_limit: 上下文预算（圆环同款 get_budget 口径）
                任一为 0 表示无法获取。
        """
        if not (self._backend and self._backend.session_manager):
            return 0, 0

        session = self._backend.get_current_session(session_id or None)
        if not session or not getattr(session, "messages", None):
            return 0, 0

        from .dependencies import engine_usage

        llm_config = None
        getter_factory = getattr(self._backend, "_session_model_config_getter", None)
        if session_id and callable(getter_factory):
            try:
                getter = getter_factory(session_id)
                llm_config = getter() if callable(getter) else None
            except Exception:
                llm_config = None
        return engine_usage.snapshot_usage_for_hooks(self._backend, session=session, llm_config=llm_config)

    def _trigger_pre_tool_use(
        self, tool_name, args, local_session_id, trigger_hooks, hook_context, hook_messages, expected
    ):
        # Trigger PreToolUse hook（同步执行，支持跳过和输出回填）
        # trigger_hooks=False 时整体跳过（引擎 HookPolicy.NONE）。
        # 仅有 PostToolUse 时，由它自行提取最近用户消息。
        current_message_text = None
        if (
            trigger_hooks
            and self._backend
            and _has_tool_hooks(getattr(self._backend, "hook_manager", None), "PreToolUse")
        ):
            _normalized_input = _hook_tool_input(args, pre=True)

            # 调用方 hook context 覆盖（如 subagent 传入 current_role="subagent"）
            _hook_ctx = hook_context or {}

            context = {
                "project_root": self._resolve_session_workdir(local_session_id) or os.getcwd(),
                # Claude Code 风格工具名（PascalCase），使第三方插件能通过
                # 'Edit|Write|MultiEdit' 等大小写敏感匹配识别工具
                "tool_name": ToolNameMapper.to_claude_style(tool_name),
                # 保留 DriFoxx 原生小写名（向后兼容）
                "tool_name_native": tool_name,
                # Claude Code 兼容字段（字段名已标准化）
                "tool_input": _normalized_input,
                "session_id": local_session_id,
                # 默认角色：主智能体。调用方可通过 hook_context 覆盖
                "current_role": _hook_ctx.get("current_role", "primary"),
                "is_subagent_call": _hook_ctx.get("is_subagent_call", False),
                "is_team_member": (
                    _hook_ctx["is_team_member"]
                    if "is_team_member" in _hook_ctx
                    else self._check_team_member(local_session_id)
                ),
            }
            file_path = args.get("path") or args.get("file")
            if file_path:
                context["file"] = file_path
            # 将工具参数注入 context，供 hook 脚本通过 stdin JSON 读取
            # webfetch 需要 url，websearch 需要 query，bash 需要 command
            if "url" in args:
                context["url"] = args["url"]
            if "query" in args:
                context["query"] = args["query"]
            if "command" in args:
                context["command"] = args["command"]
            if "format" in args:
                context["format"] = args["format"]
            # 完整的 args（DriFoxx 自有格式，向后兼容）
            context["args"] = args
            current_message_text = ""
            if self._backend.session_manager:
                session = self._backend.get_current_session(local_session_id or None)
                if session and hasattr(session, "messages"):
                    for msg in reversed(session.messages):
                        if msg.get("role") == "user":
                            current_message_text = engine_messages.content_to_text(msg.get("content", ""))
                            break

            # 同步执行 PreToolUse hooks
            results = self._backend.hook_manager.trigger_event(
                "PreToolUse",
                context=context,
                current_message=current_message_text,
                trigger_async=False,  # 关键：同步执行，才能检测 BLOCK 决策
                skip_finished_callback=hook_messages is not None,
            )

            # 检查是否有 hook 要求跳过工具执行（exit 2 或 JSON {"decision":"block"}）
            for result in results:
                if result.decision == hook_events.HookDecision.BLOCK:
                    # Hook 要求跳过工具执行，将 hook 输出作为工具结果回填
                    logger.info(
                        f"[ToolHooks] PreToolUse hook BLOCK: {tool_name}, output={result.output[:100] if result.output else 'empty'}"
                    )

                    # 🔧 Claude Code 语义对齐：BLOCK 时 hook 输出只通过 result.content 传递，
                    # 不同时走队列。避免 _inject_pending_pretool_messages() 和
                    # _build_response_message_sequence(tool_results) 双重注入。
                    # 清空队列中本应属于此 BLOCK hook 的输出（如果 add_output_to_context=True）。
                    _q = getattr(self._backend, "_pre_tool_message_queue", None)
                    if hook_messages is None and _q is not None:
                        import queue as _queue

                        while True:
                            try:
                                _q.get_nowait()
                                _q.task_done()
                            except _queue.Empty:
                                break

                    if expected is not None:
                        return current_message_text, ToolResult(False, error=result.output or "调用被 PreToolUse 阻止")
                    # 返回 hook 输出作为工具结果（单来源：result.content）
                    return current_message_text, ToolResult(
                        True,
                        content=result.output
                        or f"Tool '{tool_name}' was blocked by PreToolUse hook (exit code 2 / decision:block).",
                    )

            if hook_messages is not None:
                from .dependencies import session_hooks

                for r in results:
                    if r.success and r.add_to_context and r.output and r.output.strip():
                        hook_messages.append(
                            {
                                "role": "user",
                                "_hook_event": "PreToolUse",
                                "content": session_hooks.format_hook_output("PreToolUse", r.output, r.status_message),
                            }
                        )

        return current_message_text, None

    def runtime_hook(self, event, name, args, session_id, output, messages, *, context=None, usage=None):
        """只处理运行时指定的一次钩子，不执行工具。返回阻止原因或替换后的正文。"""
        if event == "PreToolUse":
            _, block = self._trigger_pre_tool_use(name, args, session_id, True, context, messages, True)
            return {"blocked": block.error} if block is not None else {}
        if event != "PostToolUse":
            raise ValueError(event)
        ok = output.get("ok", False)
        text = output.get("content", "")
        result = ToolResult(ok, content=text, error=None if ok else text)
        self._trigger_post_tool_use(
            name, args, result, session_id=session_id, hook_messages=messages, projected_usage=usage, context=context
        )
        return {"content": result.content} if result.content != text else {}

    def _trigger_post_tool_use(
        self,
        tool_name: str,
        args: dict,
        result=None,
        enabled: bool = True,
        current_message_text: Optional[str] = None,
        hook_messages: Optional[List[Dict]] = None,
        session_id: str = "",
        context=None,
        projected_usage: tuple[int, int] | None = None,
    ) -> None:
        """触发 PostToolUse hook（统一方法，减少重复代码）

        Args:
            tool_name: 工具名
            args: 工具参数
            result: 工具执行结果（ToolResult 或 None），用于回填结果信息
            enabled: 是否触发（引擎 HookPolicy.NONE 时 False，跳过工具级 hooks）
            current_message_text: 末条用户消息文本。execute() PreToolUse 段已算过同一值时
                直接传入复用；None（外部调用方）时保持旧路径就地重扫。
        """
        if (
            not enabled
            or not self._backend
            or not _has_tool_hooks(getattr(self._backend, "hook_manager", None), "PostToolUse")
        ):
            return

        # 获取 session_id
        local_session_id = str(session_id or self._session_id or "")
        if self._backend.session_manager:
            session = self._backend.get_current_session(local_session_id or None)
            if session:
                local_session_id = session.session_id or ""

        _normalized_input = _hook_tool_input(args, pre=False)

        context = {
            "project_root": self._resolve_session_workdir(local_session_id) or os.getcwd(),
            # Claude Code 风格工具名（PascalCase），使第三方插件能通过
            # 'Edit|Write|MultiEdit' 等大小写敏感匹配识别工具
            "tool_name": ToolNameMapper.to_claude_style(tool_name),
            # 保留 DriFoxx 原生小写名（向后兼容）
            "tool_name_native": tool_name,
            "args": args,
            # Claude Code 兼容字段（字段名已标准化）
            "tool_input": _normalized_input,
            "session_id": local_session_id,
            "window_id": getattr(self._backend, "_window_id", "") or "",
            # 【新增】让 hook 能识别当前执行角色（与 SubAgentExecutor._build_hook_context 对齐）
            "current_role": (context or {}).get("current_role", "primary"),
            "is_subagent_call": (context or {}).get("is_subagent_call", False),
        }

        # 注入工具结果信息（PostToolUse 最核心的增强）
        if result is not None:
            _MAX_RESULT_LEN = 100000  # 足够钩子脚本分析，避免 10MB+ 巨量结果撑爆 JSON
            context["result_success"] = result.success
            # 确保 content 为字符串，防止 dict/list 等非字符串类型切片报错
            # 例如 subagent_para 返回的 content 是 dict
            content = result.content
            if not isinstance(content, str):
                if content is not None:
                    content = orjson.dumps(content).decode("utf-8", errors="replace")
                else:
                    content = ""
            result_str = content or result.error or ""
            is_truncated = len(result_str) > _MAX_RESULT_LEN
            # 三种兼容字段共用一次截取结果。
            preview = result_str[:_MAX_RESULT_LEN]
            context["result_content"] = preview
            context["result_truncated"] = is_truncated
            # Claude Code 兼容格式：tool_result dict
            context["tool_result"] = {
                "success": result.success,
                "content": preview,
                "truncated": is_truncated,
                "has_error": bool(result.error),
                "error": result.error or "",
            }
            # Claude Code 兼容字段：tool_output（第三方插件如 agent-memory 依赖此字段）
            context["tool_output"] = preview
            context["tool_output_truncated"] = is_truncated

        # 注入文件路径
        file_path = args.get("path") or args.get("file")
        if file_path:
            context["file"] = file_path

        # 获取最后一条用户消息（用于 hook matcher 匹配上下文）。[Q2] 复用
        # execute() PreToolUse 段已算好的同一值：两计算点间 session.messages 无
        # 合法变更路径（Post hook 自身的 session 注入发生在本函数返回之后），
        # 重复的 reversed 全扫 + content_to_text 全量抽取是纯浪费；未传时才重扫。
        if current_message_text is None:
            current_message_text = ""
            if self._backend.session_manager:
                session = self._backend.get_current_session(local_session_id)
                if session and hasattr(session, "messages"):
                    for msg in reversed(session.messages):
                        if msg.get("role") == "user":
                            current_message_text = engine_messages.content_to_text(msg.get("content", ""))
                            break

        # ====== 注入上下文使用量信息（供 auto-compact hook 检测）======
        # worker 的本次请求已完成压缩，优先使用其服务端计量或投影估算，避免 UI 尚未更新时误交接。
        token_count, token_limit = projected_usage or self._get_context_usage_info(local_session_id)
        context["token_count"] = token_count
        context["token_limit"] = token_limit
        if token_count > 0 and token_limit > 0:
            context["token_ratio"] = token_count / token_limit
        else:
            context["token_ratio"] = 0.0
        # ============================================================

        # PostToolUse hook 同步执行，确保 hook 输出在 worker 构建消息序列前
        # 完成并注入到 session，使得 LLM 能感知 hook 的验证/处理结果
        results = self._backend.hook_manager.trigger_event(
            "PostToolUse",
            context=context,
            current_message=current_message_text,
            trigger_async=False,
            skip_finished_callback=True,
        )

        # 返回值是唯一来源；替换指令作用于工具结果，普通输出交给调用方。
        from .dependencies import session_hooks

        replaced = False
        for r in results or ():
            if not r.success or not r.output or not (text := r.output.strip()):
                continue
            if text.startswith("{"):
                try:
                    hso = _json.loads(text).get("hookSpecificOutput")
                except ValueError:
                    hso = None
                if isinstance(hso, dict) and hso.get("hookEventName") == "PostToolUse" and "replaceContent" in hso:
                    if not replaced and result is not None and result.success and isinstance(result.content, str):
                        result.content = str(hso["replaceContent"])
                        replaced = True
                        logger.debug(f"[ToolHooks] PostToolUse hook 替换了 {tool_name} 结果内容")
                    continue
                if not r.add_to_context:
                    continue
            msg = {
                "role": "user",
                "_hook_event": "PostToolUse",
                "content": session_hooks.format_hook_output("PostToolUse", text, r.status_message),
            }
            if hook_messages is not None:
                hook_messages.append(msg)
            elif (q := getattr(self._backend, "_hook_message_queue", None)) is not None:
                # 统一走可靠队列入口，维护 maxsize、保护消息和 unfinished_tasks。
                # 直接 q.put 会绕过满队列保护，且在消费失败重排时破坏 join 计数。
                from .dependencies import session_hooks

                # [并发] 共享 hook 队列由所有在跑会话的 worker 轮询消费：带触发会话归属，
                # 否则会被别的会话 worker 取走注入到错误会话。
                if local_session_id:
                    msg["_delivery_session_id"] = str(local_session_id)
                if session_hooks.put_hook_message(q, msg):
                    self._backend._hook_messages_updated.emit()
