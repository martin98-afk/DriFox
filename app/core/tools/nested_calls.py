"""主会话内嵌套调用：沿用会话可见性、中转授权与逐个工具审批。"""

import json
import time
from itertools import count

from jsonschema import Draft7Validator
from referencing import Registry

from app.tools import compact_tool_schemas
from app.tools.registry import ToolRegistry
from app.tools.tool_name_mapper import ToolNameMapper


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
        self.registry = ToolRegistry.get_instance()
        self.ids = count(1)
        self.dynamic = parent.metadata.get("nested_mode") == "session"
        self.legacy = parent.metadata["nested_tools"]
        self.forward = parent.metadata.get("nested_forwarder")

    def cancelled(self):
        return self.worker._is_cancelled or self.worker._tool_execution_cancelled

    def _check(self, deadline):
        if self.cancelled() or time.monotonic() >= deadline:
            raise InterruptedError("子调用已取消或超时")
        if self.registry.get(self.parent.name) is not self.parent:
            raise PermissionError("编排工具已变更")
        if getattr(self.worker, "_end_turn_requested", False):
            raise InterruptedError("上一工具已请求结束当前回合")

    def _visible(self):
        return {ToolNameMapper.to_native(t["function"]["name"]) for t in self.worker.tools if t.get("function")}

    def _filtered(self, schemas):
        ctx = {"session_id": self.worker.session_id, "nested_call": True}
        return compact_tool_schemas(self.registry.apply_schema_filters(schemas, ctx))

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
        if entry.team_only and (name not in visible or not self.worker.tool_executor._check_team_member()):
            return False
        if entry.metadata.get("resolve_call") and name not in visible:
            return False
        return True

    def _scope(self):
        visible = self._visible()
        denied = self.worker.tool_executor._denied_tools_for_call()
        wrapper = self.registry.get(self.forward) if self.dynamic and self.forward in visible else None
        if (
            not wrapper
            or not callable(wrapper.metadata.get("resolve_call"))
            or wrapper.name in denied
            or not self._filtered([wrapper.schema])
        ):
            wrapper = None
        return visible, denied, wrapper

    def _mcp(self):
        return getattr(self.worker.tool_executor._builtin_tools, "mcp_manager", None)

    def describe(self, name=None, query=None):
        visible, denied, wrapper = self._scope()

        def allowed(n, entry):
            return (n in visible or wrapper is not None) and self._allowed(n, entry, visible, denied)

        if query is not None:
            keyword = str(query).strip().lower()
            if not keyword:
                raise ValueError("搜索词不能为空")
            rows = []
            for entry in self.registry.list():
                if not allowed(entry.name, entry):
                    continue
                text = f"{entry.description or ''} {entry.schema.get('function', {}).get('description') or ''}"
                if keyword in entry.name.lower() or keyword in text.lower():
                    rows.append({"name": entry.name, "description": text.strip()[:200]})
            if "mcp" not in denied and (manager := self._mcp()):
                for item in manager.get_tool_schemas(include_ephemeral=True):
                    n = item["function"]["name"]
                    if not allowed(n, None):
                        continue
                    text = item["function"].get("description") or ""
                    if keyword in n.lower() or keyword in text.lower():
                        rows.append({"name": n, "description": text.strip()[:200]})
            rows.sort(key=lambda row: row["name"])
            return rows[:20]
        if name is None:
            candidates = [e.schema for e in self.registry.list() if allowed(e.name, e)]
            if "mcp" not in denied and (manager := self._mcp()):
                for item in manager.get_tool_schemas(include_ephemeral=True):
                    n = item["function"]["name"]
                    if allowed(n, None):
                        candidates.append(item)
            return sorted(item["function"]["name"] for item in self._filtered(candidates))
        if not isinstance(name, str) or not name:
            raise ValueError("工具名必须为非空字符串")
        entry = self.registry.get(name)
        if allowed(name, entry):
            if entry and self._filtered([entry.schema]):
                return entry.schema["function"]
            if (
                not entry
                and (manager := self._mcp())
                and (target := manager.nested_target(name))
                and self._filtered([{"type": "function", "function": target[0]}])
            ):
                return target[0]
        raise PermissionError(f"子工具不可用：{name}")

    def _approve(self, name, args, call_id, deadline):
        self._check(deadline)
        denied = []
        if not self.worker._check_permission(name, args, call_id, self.parent_id, denied, nested=True) or denied:
            raise PermissionError(f"子工具未获批准：{name}")
        self._check(deadline)

    def dispatch(self, name, args, deadline):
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
        if not self._filtered([{"type": "function", "function": fn}]):
            raise PermissionError(f"子工具不可用：{name}")
        normalize = self.parent.metadata.get("normalize_nested_args")
        if normalize:
            normalize(name, args)
        schema = fn.get("parameters") or {"type": "object"}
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
            or not self._filtered([{"type": "function", "function": fn}])
        ):
            raise PermissionError(f"审批期间工具已变更：{name}")
        if name == "question":
            return {"text": self.worker._nested_question(call_id, args, deadline)}
        result, content, ok = self.worker._execute_tool(name, args, call_id, expected=expected)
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
