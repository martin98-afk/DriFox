"""主会话内嵌套调用：沿用会话可见性、中转授权与逐个工具审批。"""

import json
import threading
import time
from itertools import count

from jsonschema import Draft7Validator
from referencing import Registry

from ..dependencies import tool_names, tools_registry, tool_schemas, capability_index, tool_hooks, hook_policy_api

ToolNameMapper = tool_names.ToolNameMapper


class NestedToolError(ValueError):
    """保留失败工具明确提供的输出和结构化数据，供脚本检查退出码等信息。"""

    def __init__(self, message, result):
        super().__init__(message)
        content = getattr(result, "content", None)
        self.text = content if isinstance(content, str) else ""
        self.data = getattr(result, "data", None)


class NestedCalls:
    def __init__(self, worker, parent_id, parent):
        self.worker = worker
        self.parent_id = parent_id
        self.parent = parent
        self.registry = tools_registry()
        self.ids = count(1)
        self.trace = []
        self._trace_lock = threading.Lock()
        self._active_dispatches = 0
        self.max_parallel = 0
        self.dynamic = parent.metadata.get("nested_mode") == "session"
        self.legacy = parent.metadata["nested_tools"]
        self.forward = parent.metadata.get("nested_forwarder")

    def cancelled(self):
        return self.worker._is_cancelled or self.worker._tool_execution_cancelled

    def _check(self, deadline):
        if callable(check := getattr(self.worker, "_check_tool_interjection", None)):
            check()
        if self.cancelled():
            raise InterruptedError("子调用已取消")
        if time.monotonic() >= deadline:
            raise TimeoutError("子调用超时")
        if self.registry.get(self.parent.name) is not self.parent:
            raise PermissionError("编排工具已变更")
        if getattr(self.worker, "_end_turn_requested", False):
            raise InterruptedError("上一工具已请求结束当前回合")

    def _visible(self):
        return ToolNameMapper.native_names(t["function"]["name"] for t in self.worker.tools if t.get("function"))

    def _filtered(self, schemas):
        ctx = {"session_id": self.worker.session_id, "nested_call": True}
        return tool_schemas.compact_tool_schemas(self.registry.apply_schema_filters(schemas, ctx))

    def _still_visible(self, name, schema):
        # 过滤器可能替换整个列表。留下其他定义不代表原目标通过了过滤。
        return any(item.get("function", {}).get("name") == name for item in self._filtered([schema]))

    def _allowed(self, name, entry, visible, denied):
        if name in denied or name == self.parent.name:
            return False
        if name.startswith("mcp__"):
            return self.dynamic and "mcp" not in denied and entry is None
        if not entry or entry.metadata.get("nested_tools"):
            return False
        if not self.dynamic and (
            self.legacy.get(name) != entry.source
            or entry.danger != "safe"
            or entry.metadata.get("_plugin_root_kind") != "system"
        ):
            return False
        if entry.team_only and (
            name not in visible or not self.worker.tool_resources._check_team_member(self.worker.session_id)
        ):
            return False
        if entry.metadata.get("resolve_call") and name not in visible:
            return False
        return True

    def _scope(self):
        visible = self._visible()
        denied = self.worker.tool_resources._denied_tools_for_call(None, self.worker.session_id)
        wrapper = self.registry.get(self.forward) if self.dynamic and self.forward in visible else None
        if (
            not wrapper
            or not callable(wrapper.metadata.get("resolve_call"))
            or wrapper.name in denied
            or not self._still_visible(wrapper.name, wrapper.schema)
        ):
            wrapper = None
        return visible, denied, wrapper

    def _mcp(self):
        return getattr(self.worker.tool_resources._builtin_tools, "mcp_manager", None)

    def describe(self, name=None, query=None):
        visible, denied, wrapper = self._scope()

        def allowed(n, entry):
            return (n in visible or wrapper is not None) and self._allowed(n, entry, visible, denied)

        if name is None or query is not None:
            candidates = [e.schema for e in self.registry.list() if allowed(e.name, e)]
            if "mcp" not in denied and (manager := self._mcp()):
                for item in manager.get_tool_schemas(include_ephemeral=True):
                    if allowed(item["function"]["name"], None):
                        candidates.append(item)
            visible_tools = [item["function"] for item in self._filtered(candidates)]
            if query is None:
                return sorted(fn["name"] for fn in visible_tools)
            keyword = str(query).strip().lower()
            if not keyword:
                raise ValueError("搜索词不能为空")
            rows = []
            for fn in visible_tools:
                n = fn["name"]
                entry = self.registry.get(n)
                text = f"{entry.description if entry else ''} {fn.get('description') or ''}".strip()
                if keyword in n.lower() or keyword in text.lower():
                    rows.append({"name": n, "description": text[:200]})
            rows.sort(key=lambda row: (keyword != row["name"].lower(), keyword not in row["name"].lower(), row["name"]))
            if not rows or rows[0]["name"].lower() != keyword:
                # 编排查询也复用本地索引，结果限定在当前已过滤的调用范围。
                CapabilityIndex = capability_index.CapabilityIndex

                local = CapabilityIndex.local(self.registry.list, self.registry.version())
                visible_by_name = {fn["name"]: fn for fn in visible_tools}
                ranked = []
                for _, n in local.rank(keyword[:512], CapabilityIndex(()), use_dense=False):
                    if n not in visible_by_name:
                        continue
                    fn = visible_by_name[n]
                    ranked.append({"name": n, "description": (fn.get("description") or "")[:200]})
                    if len(ranked) == 20:
                        break
                seen = {row["name"] for row in ranked}
                rows = ranked + [row for row in rows if row["name"] not in seen]
            return rows[:20]
        if not isinstance(name, str) or not name:
            raise ValueError("工具名必须为非空字符串")
        entry = self.registry.get(name)
        if allowed(name, entry):
            if entry and self._still_visible(name, entry.schema):
                return entry.schema["function"]
            if (
                not entry
                and (manager := self._mcp())
                and (target := manager.nested_target(name))
                and self._still_visible(name, {"type": "function", "function": target[0]})
            ):
                return target[0]
        raise PermissionError(f"子工具不可用：{name}")

    def _approve(self, name, args, call_id, deadline):
        self._check(deadline)
        denied = []
        if (
            not self.worker._check_permission(
                name, args, call_id, self.parent_id, denied, nested=True, deadline=deadline
            )
            or denied
        ):
            raise PermissionError(f"子工具未获批准：{name}")
        self._check(deadline)

    def dispatch(self, name, args, deadline):
        started = time.monotonic()
        succeeded = False
        requested_name = str(name)
        with self._trace_lock:
            self._active_dispatches += 1
            self.max_parallel = max(self.max_parallel, self._active_dispatches)
        try:
            result = self._dispatch(name, args, deadline)
            succeeded = True
            return result
        finally:
            row = {
                "name": requested_name[:100],
                "elapsed_ms": round((time.monotonic() - started) * 1000, 1),
                "success": succeeded,
            }
            with self._trace_lock:
                self.trace.append(row)
                self._active_dispatches -= 1

    def _dispatch(self, name, args, deadline):
        self._check(deadline)
        visible, denied, wrapper = self._scope()
        call_id = f"{self.parent_id}:{next(self.ids)}"
        entry = self.registry.get(name)
        forwarded = name not in visible or bool(entry and entry.metadata.get("resolve_call"))
        outer = None
        if forwarded:
            if not wrapper or (name in visible and entry is not wrapper):
                raise PermissionError(f"子工具不可用：{name}")
            outer = args if name == wrapper.name else {"tool_name": name, "arguments": args}
            call = {"id": call_id, "function": {"name": wrapper.name, "arguments": outer}}
            resolved = self.registry.resolve_forwarded_call(call)
            if resolved is call:
                raise PermissionError(f"子工具不可用：{name}")
            name = resolved["function"]["name"]
            args = json.loads(resolved["function"]["arguments"])
            entry = self.registry.get(name)
        if not self._allowed(name, entry, visible, denied):
            raise PermissionError(f"子工具不可用：{name}")
        if entry:
            fn, expected = entry.schema["function"], entry
        else:
            manager = self._mcp()
            target = manager.nested_target(name) if manager else None
            if not target:
                raise PermissionError(f"MCP 工具不可用：{name}")
            fn, expected = target
        if not self._still_visible(name, {"type": "function", "function": fn}):
            raise PermissionError(f"子工具不可用：{name}")
        normalize = self.parent.metadata.get("normalize_nested_args")
        if normalize:
            normalize(name, args)
        schema = entry.parameters_for_call(args) if entry else fn.get("parameters") or {"type": "object"}
        if entry and "properties" in schema and "additionalProperties" not in schema:
            schema = {**schema, "additionalProperties": False}
        # 不为第三方 schema 自动下载远程引用。
        error = next(Draft7Validator(schema, registry=Registry()).iter_errors(args), None)
        if error or not isinstance(args, dict):
            raise ValueError(f"{name} 参数错误：{error.message[:240] if error else '需要对象'}")
        if not self.worker.permission_check_callback and (not entry or entry.danger != "safe"):
            raise PermissionError(f"缺少权限检查：{name}")
        if forwarded:
            assert wrapper is not None and outer is not None
            # MCP 没有本地注册项，必须先取连接的真实 schema，过滤和校验后再审批。
            self._approve(wrapper.name, outer, call_id + ":forward", deadline)
            if self.registry.get(wrapper.name) is not wrapper or self.registry.get(name) is not entry:
                raise PermissionError("审批期间中转工具或调用目标已变更")
        self._approve(name, args, call_id, deadline)
        current, denied, current_wrapper = self._scope()
        if (
            self.registry.get(name) is not entry
            or (forwarded and current_wrapper is not wrapper)
            or (not forwarded and name not in current)
            or not self._allowed(name, entry, current, denied)
            or not self._still_visible(name, {"type": "function", "function": fn})
        ):
            raise PermissionError(f"审批期间工具已变更：{name}")
        if name == "question":
            return {"text": self.worker._nested_question(call_id, args, deadline)}
        turn = self.worker
        hooks = tool_hooks.ToolHooks(turn.tool_resources)
        fields = dict(
            tool_call_id=call_id, tool_name=name, is_team_member=turn.tool_resources._check_team_member(turn.session_id)
        )
        queue = getattr(turn, "_hook_output", None)
        if turn._should_run_hook(hook_policy_api.PreToolUseEvent(tool_args=args, **fields)):
            before = hooks.runtime_hook("PreToolUse", name, args, turn.session_id, {}, queue)
            if reason := before.get("blocked"):
                raise NestedToolError(reason, None)
        self._check(deadline)
        result, content, ok = turn._call_external(name, args, call_id, expected=expected, deadline=deadline)
        if getattr(result, "end_turn", False):
            turn._end_turn_requested = True
        if (
            result is not None
            and ok is not None
            and turn._should_run_hook(hook_policy_api.PostToolUseEvent(tool_result=content, success=ok, **fields))
        ):
            previous = result.content
            hooks._trigger_post_tool_use(name, args, result, session_id=turn.session_id, hook_messages=queue)
            if result.content != previous:
                result.data = None
                content = str(result)

        if not ok:
            raise NestedToolError(f"{name} 调用失败：{(content or '已取消')[:300]}", result)
        if entry and self.legacy.get(name) == entry.source:
            return result.data or {"text": content}
        value = {"text": content}
        if isinstance(result.content, (dict, list)):
            value["content"] = result.content
        if result.data is not None:
            value["data"] = result.data
        if result.image_data:
            value["has_image"] = True
        if result.artifacts:
            value["artifacts"] = result.artifacts
        if result.todos is not None:
            value["todos"] = result.todos
        return value
