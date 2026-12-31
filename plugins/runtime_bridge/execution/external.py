"""运行时的单次外部工具端口。回合、并行调度、重试、Hook 顺序均由内核选择。"""

from loguru import logger
from ..dependencies import conversation_hooks
from . import runtime_audit as runtime_audit_api


class ExternalCalls:
    _TOOL_CANCELLED = object()

    def _strategy_context(self, call_id, name, args):
        context = {}
        if strategy := getattr(self, "_runtime_strategy", None):
            if name in ("write", "edit", "multi_edit"):
                context.update(verify_write=True, _validate_edit=strategy.validate_edit)
            elif name == "read":
                context["_read_memo"] = lambda key, value=None: strategy.cache(call_id, key, value)
            elif name == "bash":
                from . import explicit_reads

                context["verify_tests"] = explicit_reads.test_invocation(args)
        return context

    def _backup_delete_targets(self, arguments):
        """删除类命令执行前，垃圾桶开启时把目标移入垃圾箱（软删除，可找回）

        保留与否只由垃圾桶开关（delete.trash_enabled）控制：
        开 → 目标 move 进垃圾箱目录，原命令不再实际删除；关 → 不保留，删除即真删。
        与沙箱/删除审批开关无关（2026-10-21 修复：原为审批通过后钩子，且被
        sandbox_enabled && delete_protection 双门绑死——垃圾桶开了但删除保护
        没开时永不生效，即「垃圾箱不工作」的根因）。

        挂在 `_call_external`：只有真正会执行的命令才会到这里（deny 已拒、
        审批被拒均不进），不会对未执行的命令产生垃圾箱残留。
        显式传 workdir（同 `_sandbox_verdict`）：相对路径目标按工作目录解析，
        否则按进程 cwd 解析会静默漏移（2026-10-13 同款问题）。
        """
        try:
            command = str(dict(arguments or {}).get("command") or "")
            if not command:
                return
            from pathlib import Path

            from ..dependencies import sandbox_config, sandbox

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
                backend = getattr(self.tool_resources, "_backend", None)
                session_id = str(getattr(self, "session_id", "") or "")
                get_workdir = getattr(backend, "get_session_workdir", None)
                if session_id and callable(get_workdir):
                    wd = get_workdir(session_id)
                else:
                    wd = self.tool_resources.get_workdir()
            except Exception:  # noqa: BLE001 - 取不到基准时回退内部默认
                wd = None
            workdir = Path(wd) if wd else None
            # 删除豁免路径内的目标不保留（豁免语义 = 完全不干预，与审批口径一致）
            if sandbox.delete_exempt(command, cfg, workdir=workdir):
                return
            from ..dependencies import base_paths

            trash_root = base_paths.get_app_data_dir() / "backups" / "deletes"
            sandbox.stash_delete_targets_to_trash(command, trash_root, workdir=workdir)
        except Exception as e:  # noqa: BLE001 - 垃圾箱失败不阻断执行
            logger.warning(f"[Sandbox] 删除垃圾箱异常: {e}")

    def _call_external(self, tool_name, arguments, tool_call_id, *, expected=None, deadline=None):
        """执行单个工具调用。"""
        audit = self._runtime_audit()
        from ..dependencies import tools_registry, tools_results

        entry = tools_registry().get(tool_name)
        strategy = None
        extra = {}
        if audit:
            scope = runtime_audit_api.scope

            granted = audit.consume(tool_call_id, tool_name, scope(self, arguments, tool_name))

            # PreToolUse 返回后、真正执行前再次核验。仅在当前调用栈中持有许可。
            def valid_target(target_name, params):
                return audit.validate(granted, tool_name, scope(self, params, target_name))

            extra["_runtime_target"] = valid_target
            if (
                expected is None
                and entry
                and entry.source == "plugin:system-core"
                and entry.metadata.get("_plugin_root_kind") == "system"
            ):
                strategy = self.__dict__.get("_runtime_strategy")
                if strategy and not strategy.guard(tool_name, arguments):
                    blocked = tools_results.ToolResult(
                        False, error="相同参数上次修改失败。请先重新读取目标，核对原文后再修改。"
                    )
                    return blocked, str(blocked), False
                extra["_provider_context"] = self._strategy_context(tool_call_id, tool_name, arguments)
                extra["_provider_entry"] = entry
        # 删除类命令执行前一律备份（独立于沙箱/删除保护开关，见方法 docstring）
        if callable(check := getattr(self, "_check_tool_interjection", None)):
            check()
        self._backup_delete_targets(arguments)

        is_team = conversation_hooks.member(
            getattr(self.tool_resources, "_backend", None), str(getattr(self, "session_id", "") or "")
        )

        batch = self.__dict__.get("_read_batch")
        if batch and tool_call_id in batch.calls:
            extra["_explicit_read"] = batch
        if expected is not None:
            extra["_expected_entry"] = expected
            extra["_nested_deadline"] = deadline
        elif entry and entry.metadata.get("nested_tools"):
            extra["_expected_entry"] = entry
            from . import nested_calls

            extra["_nested_dispatch"] = nested_calls.NestedCalls(self, tool_call_id, entry)
        try:
            call = self.tool_resources.bind(
                tool_name,
                call_id=tool_call_id,
                context={
                    **extra,
                    "_projected_usage": self.__dict__.get("_projected_usage"),
                    "_session_events": getattr(self, "_session_events", None),
                    "_cancelled": lambda: self._is_cancelled or self._tool_execution_cancelled,
                    "current_role": "primary",
                    "is_subagent_call": False,
                    "is_team_member": is_team,
                    "session_id": str(getattr(self, "session_id", "") or ""),
                },
            )
            if callable(check):
                check()
            result = call(arguments)
            if strategy:
                strategy.capture(tool_call_id, tool_name, arguments, result)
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
                audit,
                tool_call_id,
                tool_name,
                success,
                result_content,
                getattr(result, "content", None),
                getattr(result, "artifacts", None),
            )
        events = getattr(self, "_session_events", None)
        if events:
            events.emit("tool", name=tool_name, success=success, handler_failed=result is None)
        return result, result_content, success
