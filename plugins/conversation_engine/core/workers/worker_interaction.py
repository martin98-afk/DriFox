"""运行时共用的会话信号、提问、审批与安全策略。独立于模型请求和推理循环。"""
import concurrent.futures
import time
from typing import Any, Dict, List, Optional

import orjson as json
from loguru import logger

from ...dependencies import dispatch


def _build_deny_message(reason: str) -> str:
    """构造工具被拒绝时的结果文案（模型侧可见）

    reason 为空 → 与改造前逐字一致；非空 → 追加用户反馈，让模型知道该怎么改。
    抽成模块级函数以便测试直测真实实现（`_check_permission` 内含串行锁 + 0.1s
    轮询等待，无法在单测中同步调用）。
    """
    msg = "Error: Permission denied by user"
    if reason:
        msg += f". User feedback: {reason}"
    return msg



def _check_team_member(backend, session_id: str = "") -> bool:
    """有执行会话时只按该会话判断团队身份。"""
    from ...dependencies import tools_team_members

    return tools_team_members.check_team_member(session_id or backend)


def _check_team_leader(backend, session_id: str = "") -> bool:
    """检查当前会话/窗口是否是团队 leader（与 _check_team_member 同口径：默认团队）

    Stop hook 用它跳过「回报告」指令：leader 的职责是收成员报告并汇总，
    再要求它 team_send_message 回报告只会自己发给自己。
    """
    try:
        from ...dependencies import teams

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


class SessionInteraction:
    _TOOL_CANCELLED = object()
    _hook_policy_obj = None

    content_received = dispatch.Event()
    reasoning_content_received = dispatch.Event()  # DeepSeek thinking mode
    output_phase_finished = dispatch.Event()  # 本次模型调用输出已定型
    thinking_started = dispatch.Event()  # 新一轮思考开始（多轮工具迭代时每轮触发）
    error_occurred = dispatch.Event()
    finished_with_content = dispatch.Event()
    finished_with_messages = dispatch.Event()
    queued_user_injected = dispatch.Event()  # 本轮消费到 N 条用户插话（繁忙时插话发送）
    compaction_status_changed = dispatch.Event()
    context_checkpoint = dispatch.Event()
    context_activity = dispatch.Event()
    tool_call_started = dispatch.Event()
    tool_args_updated = dispatch.Event()  # 工具参数流式更新 (tool_call_id, tool_name, partial_args)
    tool_result_received = dispatch.Event()
    question_asked = dispatch.Event()  # id, questions, extra
    permission_approval_requested = dispatch.Event()
    retry_status = dispatch.Event()  # error_type, attempt, max_retries, wait_time
    retry_resolved = dispatch.Event()  # 重试成功，恢复正常状态
    context_updated = dispatch.Event()  # token_count, limit, from_api，每轮 API 调用后实时更新

    def provide_answer(self, answer: str):
        self._pending_answer = answer
        self._answer_event.set()

    def set_session_permission_cache(self, tool_name: str, allowed: bool = True):
        """设置会话级权限缓存（本次会话允许）"""
        if allowed:
            self._permission_cache.allow_session(tool_name)
        else:
            self._permission_cache.deny(tool_name)

    @property
    def _permission_pending(self):
        requests = self._approval_broker.pending()
        if not requests:
            return None
        request = requests[0]
        return {"tool_call_id": request.request_id, "tool_name": request.tool_name, "arguments": request.arguments}

    def approve_permission(self, tool_call_id: str, auto_allow: bool = False, session_allow: bool = False):
        remember = "session" if session_allow else "round" if auto_allow else ""
        return self._approval_broker.resolve(tool_call_id, "allow", remember=remember)

    def deny_permission(self, tool_call_id: str, reason: str = ""):
        return self._approval_broker.resolve(tool_call_id, "deny", reason=reason or "")


    def _emit_cancelled_tool_result(self, tc):
        """发射单个工具被取消的结果信号"""
        tool_name = tc["function"]["name"]
        tool_call_id = tc["id"]
        try:
            args = json.loads(tc["function"]["arguments"])
        except Exception:
            args = {}
        self._emit_with_callback(
            "tool_result_received",
            self.tool_result_received,
            tool_call_id,
            tool_name,
            args,
            type("ToolResult", (), {"success": False, "content": None, "error": "用户中止"})(),
        )


    def _handle_question_tool(self, tool_call_id, arguments):
        """处理 question 工具调用（阻塞等待用户回答）"""
        if audit := self._runtime_audit():
            from .runtime_audit import scope

            audit.consume(tool_call_id, "question", scope(self, arguments, "question"))
        questions = arguments.get("questions", [])
        if not questions and "question" in arguments:
            questions = [
                {
                    "question": arguments["question"],
                    "options": arguments.get("options", []),
                    "multiple": arguments.get("multiple", False),
                }
            ]
        # 规范化选项格式
        for q in questions:
            opts = q.get("options", [])
            normalized = []
            for opt in opts:
                if isinstance(opt, str):
                    normalized.append({"label": opt, "description": ""})
                elif isinstance(opt, dict):
                    desc = opt.get("description", "")
                    label = opt.get("label")
                    if not label:
                        for key in ("name", "text", "value", "title"):
                            label = opt.get(key)
                            if label:
                                break
                    if not label:
                        if desc and len(opt) <= 1:
                            label = desc
                            desc = ""
                        else:
                            for v in opt.values():
                                if isinstance(v, str):
                                    label = v
                                    break
                            if not label:
                                label = str(opt)
                    normalized.append({"label": label, "description": desc})
                else:
                    normalized.append({"label": str(opt), "description": ""})
            q["options"] = normalized
        extra = {"tool_call_id": tool_call_id}
        # 同步订阅者可以在收到事件的调用栈内立即作答。
        self._question_pending = {"tool_call_id": tool_call_id, "questions": questions}
        self._emit_with_callback("question_asked", self.question_asked, tool_call_id, questions, extra)
        return None  # 通知 run() 等待用户回答

    # 审核上下文字段上限（字符）：审批是阻塞链，prompt 越长 worker 等待越久
    _APPROVAL_CTX_USER_LIMIT = 1000
    _APPROVAL_CTX_ARGS_LIMIT = 200

    def _build_approval_context(self, tool_name: str, tool_call_id: str) -> Optional[Dict[str, Any]]:
        """构造 AI 审核用的任务上下文（B 档：用户目标 + 本轮轨迹摘要）

        背景：审核 prompt 原先只有 tool_name/arguments/workdir，模型无从判断
        操作与本次任务目标的关系，只能按操作类型清单枚举对照（见
        approval_review._PROMPT_TEMPLATE）。这里补齐两样它缺的信息：
        最近一条用户消息（目标）+ 本轮已发起的工具调用（轨迹，不含结果体）。

        - 数据全部取自 worker 线程本地（_current_session_messages /
          _current_tool_calls），不跨线程取，避免与主线程竞态。
        - 排除当前 tool_call_id：并行路径下 _current_tool_calls 含全部待执行
          工具，不排除会把「正在审的这个工具自己」写进轨迹，纯噪声。
        - 取不到任何一项时返回 None，prompt 退回无上下文形态（新增信息而非
          新增依赖，缺失不得阻断审核链）。
        """
        from ..conversation.message_content import content_to_text

        user_goal = ""
        try:
            for msg in reversed(self._current_session_messages or []):
                if isinstance(msg, dict) and msg.get("role") == "user":
                    # 占位符关闭：user_goal 是「用户目标文本」，[图片] 占位属于
                    # 导出视图语义，混进目标串污染审批弹窗与测试断言（C2-3）
                    user_goal = content_to_text(
                        msg.get("content", ""), include_image_placeholder=False
                    )
                    break
        except Exception as e:  # noqa: BLE001 - 上下文是增强项，失败不得阻断
            logger.debug(f"[Permission] 审核上下文用户目标提取失败: {e}")
            user_goal = ""

        steps = []
        try:
            for tc in (self._current_tool_calls or {}).values():
                if not isinstance(tc, dict):
                    continue
                if tc.get("id") == tool_call_id:
                    continue
                func = tc.get("function") or {}
                name = str(func.get("name") or "")
                if not name:
                    continue
                raw_args = func.get("arguments", "{}")
                if not isinstance(raw_args, str):
                    try:
                        # orjson 无 ensure_ascii 参数（输出恒为 UTF-8 原文）
                        raw_args = json.dumps(raw_args).decode("utf-8")
                    except Exception:  # noqa: BLE001
                        raw_args = str(raw_args)
                if len(raw_args) > self._APPROVAL_CTX_ARGS_LIMIT:
                    raw_args = raw_args[: self._APPROVAL_CTX_ARGS_LIMIT] + "…"
                steps.append({"tool": name, "args": raw_args})
        except Exception as e:  # noqa: BLE001
            logger.debug(f"[Permission] 审核上下文轨迹提取失败: {e}")
            steps = []

        if not user_goal and not steps:
            return None
        ctx: Dict[str, Any] = {"current_tool": tool_name}
        if user_goal:
            ctx["user_goal"] = user_goal[: self._APPROVAL_CTX_USER_LIMIT]
        if steps:
            ctx["round_steps"] = steps
        return ctx

    def _runtime_audit(self):
        return getattr(self.__dict__.get("_session"), "audit", None) or self.__dict__.get("_audit")

    def _check_permission(self, tool_name, arguments, tool_call_id, round_id, results, *, nested=False, deadline=None):
        audit = self._runtime_audit()
        target = ""
        if audit:
            from .runtime_audit import scope, targets

            target = scope(self, arguments, tool_name)
            audit.request(tool_call_id, tool_name, target, parent=round_id if nested else "", resources=targets(arguments))
        previous = len(results)
        allowed = self._host_permission(
            tool_name, arguments, tool_call_id, round_id, results, nested=nested, deadline=deadline
        )
        if audit:
            state = "cancelled" if not allowed else "denied" if len(results) != previous else "approved"
            audit.decide(tool_call_id, tool_name, target, state, deadline=deadline)
        return allowed

    def _reuse_human_approval(self, tool_name):
        if not self._permission_cache.is_allowed(tool_name):
            return False
        session = str(getattr(self, "session_id", "") or "")
        if not session:
            return True
        from ...dependencies import teams

        try:
            return teams().permissions.allows_cached_approval(session)
        except Exception:
            # 查不到归属时仍须重新走策略判定。
            return False

    def _host_permission(self, tool_name, arguments, tool_call_id, round_id, results, *, nested=False, deadline=None):
        """
        权限检查。返回 False 表示取消/已处理（调用方应 return None），
        True 表示继续执行。
        当权限被拒绝时，自动追加错误结果到 results。
        """
        # 团队工具：无条件放行（schema 层已按团队成员身份过滤，执行层不再拦截）
        from ...dependencies import tools_registry

        if tool_name in tools_registry().team_only_tools():
            return True

        # 沙箱检查（L1）：deny 直接拒；confirm 强制走本次审批（绕过工具名缓存）
        sandbox_verdict = self._sandbox_verdict(tool_name, arguments)
        if sandbox_verdict == "deny":
            logger.info(f"[Sandbox] tool={tool_name} 被沙箱拦截")
            self._emit_with_callback(
                "tool_result_received",
                self.tool_result_received,
                tool_call_id,
                tool_name,
                arguments,
                type("ToolResult", (), {"success": False, "error": f"命令被安全中心拦截: {arguments}"})(),
            )
            results.append(
                {
                    "role": "tool",
                    "tool_call_id": tool_call_id,
                    "name": tool_name,
                    "success": False,
                    "content": f"Error: blocked by security center (sandbox): {arguments}",
                    "round_id": round_id,
                }
            )
            return True

        if (nested or sandbox_verdict == "confirm") and self.permission_check_callback:
            # 沙箱要求确认也不能绕过工具本身的显式拒绝。
            permission_result = self.permission_check_callback(tool_name, arguments)
            if permission_result not in ("allow", "ask"):
                permission_result = "deny"
            elif sandbox_verdict == "confirm":
                permission_result = "ask"
        elif sandbox_verdict == "confirm":
            permission_result = "ask"
        elif not self.permission_check_callback:
            return True
        elif self._reuse_human_approval(tool_name):
            logger.info(f"[Permission] 使用缓存: tool={tool_name}")
            return True
        else:
            permission_result = self.permission_check_callback(tool_name, arguments)

        if permission_result == "deny":
            # 🛡️ 工具被关闭/禁用：直接拒绝执行，追加错误结果，通知 UI
            logger.info(f"[Permission] tool={tool_name} 被拒绝（工具开关关闭）")
            self._emit_with_callback(
                "tool_result_received",
                self.tool_result_received,
                tool_call_id,
                tool_name,
                arguments,
                type("ToolResult", (), {"success": False, "error": f"Tool '{tool_name}' is disabled by tool toggle"})(),
            )
            results.append(
                {
                    "role": "tool",
                    "tool_call_id": tool_call_id,
                    "name": tool_name,
                    "success": False,
                    "content": f"Error: Tool '{tool_name}' is disabled (set tool_toggles to enable)",
                    "round_id": round_id,
                }
            )
            return True  # 已处理，继续对话（工具不会真正执行）

        if permission_result == "ask":
            # 同一会话串行请求审批，避免并发调用覆盖审批上下文
            with self._permission_serializer:
                if deadline is not None and time.monotonic() >= deadline:
                    raise TimeoutError("等待子工具审批超时")
                # 再次检查缓存（可能已被其他线程处理）
                if not nested and sandbox_verdict != "confirm" and self._reuse_human_approval(tool_name):
                    return True
                # 审核上下文（供 AI 审批 prompt 使用）：构造放在 emit 前、锁内，
                # 保证宿主读到的上下文与本次请求匹配；失败不阻断（返回 None）
                self._approval_context = self._build_approval_context(tool_name, tool_call_id)
                from .team_review import review_member_tool

                _guard_exempt_prev = getattr(self, "_guard_exempt", False)
                self._guard_exempt = True
                try:
                    review = review_member_tool(
                        self.tool_executor,
                        str(getattr(self, "session_id", "") or ""),
                        tool_name,
                        arguments,
                        cancelled=lambda: self._is_cancelled or self._tool_execution_cancelled or self._lifetime_expired(),
                        deadline=deadline,
                        context=self._approval_context,
                    )
                    if review is None:
                        human = self._wait_frontend_permission(tool_call_id, tool_name, arguments, deadline)
                        if human is None:
                            return False
                    elif self._lifetime_expired():
                        return False
                    elif deadline is not None and time.monotonic() >= deadline:
                        raise TimeoutError(f"等待子工具 {tool_name} 审批超时")
                finally:
                    self._guard_exempt = _guard_exempt_prev

                if self._is_cancelled or self._tool_execution_cancelled:
                    self._emit_cancelled_tool_result(
                        {"id": tool_call_id, "function": {"name": tool_name, "arguments": "{}"}}
                    )
                    return False

                approved, deny_reason = review if review is not None else human
                if not approved:
                    deny_msg = (
                        f"Error: Team Leader 未批准本次工具调用。{deny_reason}"
                        if review is not None else _build_deny_message(deny_reason)
                    )
                    self._emit_with_callback(
                        "tool_result_received",
                        self.tool_result_received,
                        tool_call_id,
                        tool_name,
                        arguments,
                        type("ToolResult", (), {"success": False, "error": deny_msg})(),
                    )
                    results.append(
                        {
                            "role": "tool",
                            "tool_call_id": tool_call_id,
                            "name": tool_name,
                            "success": False,
                            "content": deny_msg,
                            "round_id": round_id,
                        }
                    )
                    return True  # 已处理，继续（但不会执行工具）

        return True  # 允许执行

    def _wait_frontend_permission(self, tool_call_id, tool_name, arguments, deadline):
        # 每个 worker 持有独立的 broker，工具审批在 _permission_serializer 内串行。
        # 参数只保存在本地会话，运行时插件和审计端口仍只收到脱敏摘要。
        from fox_runtime.approval import ApprovalRequest
        from fox_runtime.ports import PermissionDecision

        future = self._approval_broker.begin(ApprovalRequest(tool_call_id, tool_name, arguments, {}))
        try:
            if self._is_cancelled or self._tool_execution_cancelled:
                return None
            self._emit_with_callback(
                "permission_approval_requested", self.permission_approval_requested, tool_call_id, tool_name, arguments
            )
            while not self._is_cancelled and not self._tool_execution_cancelled:
                if self._lifetime_expired():
                    return None
                wait_s = 1.0 if deadline is None else min(1.0, deadline - time.monotonic())
                if wait_s <= 0:
                    raise TimeoutError(f"等待子工具 {tool_name} 审批超时")
                try:
                    reply = future.result(timeout=wait_s)
                except concurrent.futures.CancelledError:
                    return None
                except TimeoutError:
                    continue
                if self._is_cancelled or self._tool_execution_cancelled:
                    return None
                if reply.decision is not PermissionDecision.ALLOW:
                    return False, reply.reason
                if reply.remember == "round":
                    self._permission_cache.allow_round(tool_name)
                elif reply.remember == "session":
                    self._permission_cache.allow_session(tool_name)
                return True, ""
            return None
        finally:
            future.cancel()

    def _sandbox_verdict(self, tool_name, arguments):
        """沙箱判定；检查异常时拒绝本次调用。

        显式传本执行器的 workdir：`_current_workdir()` 回退源是全局单例，
        多窗口并发时会拿到"最后一次调用者"的 workdir（串味）。
        """
        try:
            from ...dependencies import sandbox

            return sandbox.executor_sandbox_verdict(self.tool_executor, tool_name, arguments)
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[Sandbox] 检查失败，已拒绝工具 {tool_name}: {e}")
            return "deny"

    def _backup_delete_targets(self, arguments):
        """删除类命令执行前，垃圾桶开启时把目标移入垃圾箱（软删除，可找回）

        保留与否只由垃圾桶开关（delete.trash_enabled）控制：
        开 → 目标 move 进垃圾箱目录，原命令不再实际删除；关 → 不保留，删除即真删。
        与沙箱/删除审批开关无关（2026-10-21 修复：原为审批通过后钩子，且被
        sandbox_enabled && delete_protection 双门绑死——垃圾桶开了但删除保护
        没开时永不生效，即「垃圾箱不工作」的根因）。

        挂在 `_execute_tool`：只有真正会执行的命令才会到这里（deny 已拒、
        审批被拒均不进），不会对未执行的命令产生垃圾箱残留。
        显式传 workdir（同 `_sandbox_verdict`）：相对路径目标按工作目录解析，
        否则按进程 cwd 解析会静默漏移（2026-10-13 同款问题）。
        """
        try:
            command = str(dict(arguments or {}).get("command") or "")
            if not command:
                return
            from pathlib import Path

            from ...dependencies import sandbox_config, sandbox

            # 用严格判据（垃圾桶口径）而非审批宽松判据：宽松判据把
            # find -delete / git clean -fdx / 解释器删除 都算作删除命令，
            # 但那些命令的目标无法静态定位，进垃圾桶只会搬错东西。
            if not sandbox.is_trash_delete_command(command):
                return
            cfg = sandbox_config()
            if not cfg.get("delete.trash_enabled") or sandbox.os_sandbox_requested(cfg):
                # 受限命令由沙箱内的进程操作文件，宿主不能预先移动目标。
                return
            wd = None
            try:
                backend = getattr(self.tool_executor, "_backend", None)
                session_id = str(getattr(self, "session_id", "") or "")
                get_workdir = getattr(backend, "get_session_workdir", None)
                if session_id and callable(get_workdir):
                    wd = get_workdir(session_id)
                else:
                    wd = self.tool_executor.get_workdir()
            except Exception:  # noqa: BLE001 - 取不到基准时回退内部默认
                wd = None
            workdir = Path(wd) if wd else None
            # 删除豁免路径内的目标不保留（豁免语义 = 完全不干预，与审批口径一致）
            if sandbox.delete_exempt(command, cfg, workdir=workdir):
                return
            from ...dependencies import base_paths

            trash_root = base_paths.get_app_data_dir() / "backups" / "deletes"
            sandbox.stash_delete_targets_to_trash(command, trash_root, workdir=workdir)
        except Exception as e:  # noqa: BLE001 - 垃圾箱失败不阻断执行
            logger.warning(f"[Sandbox] 删除垃圾箱异常: {e}")

    def _nested_question(self, call_id, args, deadline):
        """主会话按原生提问信号等待，只把答案交回调用方。"""
        if self._question_pending or not args.get("questions"):
            raise ValueError("有待答问题或问题列表为空")
        self._answer_event.clear()
        self._pending_answer = None
        previous = getattr(self, "_guard_exempt", False)
        self._guard_exempt = True
        try:
            self._handle_question_tool(call_id, args)
            while self._pending_answer is None:
                if self._is_cancelled or self._tool_execution_cancelled:
                    raise InterruptedError("提问已取消")
                if time.monotonic() >= deadline:
                    raise TimeoutError("等待用户回答超时")
                self._answer_event.wait(0.25)
            if audit := self._runtime_audit():
                from . import runtime_audit

                runtime_audit.result(audit, call_id, "question", True, self._pending_answer)
            return self._pending_answer
        finally:
            self._question_pending = self._pending_answer = None
            self._answer_event.clear()
            self._guard_exempt = previous



    def _assistant_hook(
        self,
        event_name: str,
        current_messages: List[Dict],
        current_session_messages: List[Dict],
        extra_context: Dict = None,
        *, append=None, member=_check_team_member, leader=_check_team_leader,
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
        from ..conversation.backend import _make_hook_message

        # Hook 参与级别拦截：消息级事件（PreAssistantMessage/PostAssistantMessage/Stop）
        # 由 hook policy 插件决定（plugins/system-hook-policies/hook_policies/）。
        # 默认 AllHookPolicy 触发所有事件（兼容原 HookPolicy.ALL）；
        # 插件自建引擎可传 hook_policy=NONE 或 hook_policy_id="none"。
        from ...contracts.hook_policy import (
            PostAssistantMessageEvent,
            PreAssistantMessageEvent,
            StopEvent,
        )

        try:
            worker_session_id = str(getattr(self, "session_id", "") or "")
        except RuntimeError:
            worker_session_id = ""
        backend_for_team = getattr(self.tool_executor, "_backend", None)

        def _team_check(checker, backend, session_id):
            try:
                return checker(backend, session_id) if session_id else checker(backend)
            except TypeError:
                # 兼容旧的测试替身和第三方 worker checker，它们只接收 backend。
                return checker(backend)

        is_team = _team_check(member, backend_for_team, worker_session_id)

        # 提前计算 current_message_text：事件构造与后续 trigger_event 都依赖它，
        # 必须在事件构造（PreAssistantMessageEvent/PostAssistantMessageEvent）之前赋值，
        # 否则会因延迟绑定触发 UnboundLocalError。
        current_message_text = ""
        if event_name in ("PreAssistantMessage", "PostAssistantMessage"):
            for msg in reversed(current_session_messages):
                if msg.get("role") == "user":
                    from ..conversation.message_content import content_to_text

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
            backend = getattr(self.tool_executor, "_backend", None)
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
            if not workdir and not (_session_id and callable(get_workdir)) and backend.tool_executor:
                workdir = backend.tool_executor.get_workdir()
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
                # 【新增】让 hook 能识别当前执行角色（与 subagent_worker._build_hook_context 对齐）
                "current_role": "primary",
                "is_subagent_call": False,
                # 团队上下文：当前会话（回退窗口）是否是团队成员
                "is_team_member": _team_check(member, backend, _session_id),
                # 团队 leader 标记：Stop hook 据此跳过「回报告」指令（leader 只汇总）
                "is_team_leader": _team_check(leader, backend, _session_id),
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
                    if append is not None:
                        append(msg)

                    logger.debug(
                        f"[HookManager] Worker hook injected: {event_name}, message: {msg.get('content', '')[:100]}..."
                    )

                # 检查 BLOCK 决策（Claude Code Stop hook 强制续命机制）
                # HookDecision.BLOCK 来自 hook_manager.py，对应：
                #   - command hook exit code 2
                #   - JSON 输出 {"decision": "block", ...}
                # 仅 Stop 事件实际消费该决策；其他事件也透传，由调用方决定
                try:
                    from ..hooks.hook_manager import HookDecision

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
        from ..context.usage import snapshot_usage_for_hooks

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
        except (json.JSONDecodeError, TypeError, ValueError):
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
            from ...registries.hook_policy_registry import HookPolicyRegistry
            from ...contracts.hook_policy import (
                SCOPE_MAIN,
                HookDecision,
                HookEvent,
            )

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
            from ...contracts.hook_policy import HookDecision, HookEvent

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

    def _execute_tool(self, tool_name, arguments, tool_call_id, *, expected=None, deadline=None, runtime_hooks=False):
        """执行单个工具调用。"""
        audit = self._runtime_audit()
        extra = {}
        if audit:
            from .runtime_audit import scope

            granted = audit.consume(tool_call_id, tool_name, scope(self, arguments, tool_name))

            # PreToolUse 返回后、真正执行前再次核验。仅在当前调用栈中持有许可。
            def valid_target(target_name, params):
                return audit.validate(granted, tool_name, scope(self, params, target_name))

            extra["_runtime_target"] = valid_target
            if (strategy := self.__dict__.get("_runtime_strategy")) and expected is None:
                extra["_runtime_strategy"] = strategy
        # 删除类命令执行前一律备份（独立于沙箱/删除保护开关，见方法 docstring）
        self._backup_delete_targets(arguments)

        from ...contracts.hook_policy import PreToolUseEvent

        is_team = _check_team_member(
            getattr(self.tool_executor, "_backend", None), str(getattr(self, "session_id", "") or "")
        )
        # Hook 参与级别：按 hook policy 插件判定 PreToolUse / PostToolUse 是否触发。
        # 默认 AllHookPolicy 触发全部（兼容原 HookPolicy.ALL）；
        # NONE / tool_only 插件可声明更精细的过滤。
        pre_ev = PreToolUseEvent(
            tool_name=tool_name,
            tool_args=arguments if isinstance(arguments, dict) else {},
            tool_call_id=tool_call_id,
            current_role="primary",
            is_subagent_call=False,
            is_team_member=is_team,
        )
        trigger_hooks = not runtime_hooks and self._should_run_hook(pre_ev)
        from ...dependencies import tools_registry

        batch = self.__dict__.get("_read_batch")
        if batch and tool_call_id in batch.calls:
            extra["_explicit_read"] = batch
        if expected is not None:
            extra["_expected_entry"] = expected
            extra["_nested_deadline"] = deadline
        elif (entry := tools_registry().get(tool_name)) and entry.metadata.get("nested_tools"):
            extra["_expected_entry"] = entry
            from ...dependencies import nested_calls

            extra["_nested_dispatch"] = nested_calls.NestedCalls(self, tool_call_id, entry)
        try:
            result = self.tool_executor.execute(
                tool_name,
                arguments,
                call_id=tool_call_id,
                # Hook 参与级别（hook policy 插件）：判定 PreToolUse/PostToolUse 是否触发
                trigger_hooks=trigger_hooks,
                hook_context={
                    **extra,
                    "_projected_usage": self.__dict__.get("_projected_usage"),
                    "_session_events": getattr(self, "_session_events", None),
                    "_cancelled": lambda: self._is_cancelled or self._tool_execution_cancelled,
                    "current_role": "primary",
                    "is_subagent_call": False,
                    "is_team_member": is_team,
                    # [并发] 调用方会话归属：共享 ToolExecutor 的实例级 _session_id 由
                    # UI 切会话驱动，并发会话下会指向窗口当前会话（文件记录/hook 串台）。
                    "session_id": str(getattr(self, "session_id", "") or ""),
                },
            )
        except Exception as e:
            logger.exception(f"[Tool] Tool '{tool_name}' execution failed: {e}")
            return None, f"Tool execution error: {str(e)}", False

        if self._is_cancelled or self._tool_execution_cancelled:
            self._emit_with_callback(
                "tool_result_received",
                self.tool_result_received,
                tool_call_id,
                tool_name,
                arguments,
                {"success": False, "content": None, "error": "用户中止"},
            )
            return self._TOOL_CANCELLED, None, None

        result_content = str(result) if result else ""
        success = bool(getattr(result, "success", True)) if result else False
        if audit and expected is not None:
            from . import runtime_audit

            runtime_audit.result(
                audit, tool_call_id, tool_name, success, result_content, getattr(result, "content", None),
                getattr(result, "artifacts", None),
            )
        events = getattr(self, "_session_events", None)
        if events:
            events.emit("tool", name=tool_name, success=success,
                        handler_failed=result is None)
        # 工具显式要求本轮收尾（插件通用契约 ToolResult.end_turn）：模型常会在此类
        # 工具返回后继续调工具/继续输出，本轮不结束 → 需要本轮结束才生效的后续动作
        # （交接的动作队列：停流→新建→发继续指令）永远等不到 drain。
        try:
            if getattr(result, "end_turn", False):
                self._end_turn_requested = True
        except Exception:
            pass
        return result, result_content, success
