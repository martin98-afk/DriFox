"""提问、审批与安全策略。独立于模型请求和推理循环。"""

import concurrent.futures
import time
from typing import Any, Dict, Optional

import orjson as json
from loguru import logger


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


class SessionInteraction:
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
            from ..dependencies import runtime_audit_api

            scope = runtime_audit_api.scope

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
        from ..dependencies import message_content_api

        content_to_text = message_content_api.content_to_text

        user_goal = ""
        try:
            for msg in reversed(self._current_session_messages or []):
                if isinstance(msg, dict) and msg.get("role") == "user":
                    # 占位符关闭：user_goal 是「用户目标文本」，[图片] 占位属于
                    # 导出视图语义，混进目标串污染审批弹窗与测试断言（C2-3）
                    user_goal = content_to_text(msg.get("content", ""), include_image_placeholder=False)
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
            from ..dependencies import runtime_audit_api

            scope = runtime_audit_api.scope
            targets = runtime_audit_api.targets

            target = scope(self, arguments, tool_name)
            audit.request(
                tool_call_id, tool_name, target, parent=round_id if nested else "", resources=targets(arguments)
            )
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
        from ..dependencies import teams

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
        from ..dependencies import tools_registry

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
                from ..dependencies import team_review_api

                review_member_tool = team_review_api.review_member_tool

                _guard_exempt_prev = getattr(self, "_guard_exempt", False)
                self._guard_exempt = True
                try:
                    review = review_member_tool(
                        self.tool_resources,
                        str(getattr(self, "session_id", "") or ""),
                        tool_name,
                        arguments,
                        cancelled=lambda: (
                            self._is_cancelled or self._tool_execution_cancelled or self._lifetime_expired()
                        ),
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
                        if review is not None
                        else _build_deny_message(deny_reason)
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
        from .broker import ApprovalRequest
        from .broker import PermissionDecision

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
            from ..dependencies import sandbox

            return sandbox.executor_sandbox_verdict(self.tool_resources, tool_name, arguments)
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[Sandbox] 检查失败，已拒绝工具 {tool_name}: {e}")
            return "deny"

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
                from ..dependencies import runtime_audit_api as runtime_audit

                runtime_audit.result(audit, call_id, "question", True, self._pending_answer)
            return self._pending_answer
        finally:
            self._question_pending = self._pending_answer = None
            self._answer_event.clear()
            self._guard_exempt = previous
