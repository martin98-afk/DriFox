"""无窗口的工具会话。只开放允许脱离主窗口的工具，审批后复核注册身份和范围。"""

import json
import os
from copy import deepcopy
from pathlib import Path
from threading import Event, Lock, RLock

from .. import toolkit
from ..dependencies import base_settings
from ..services.catalog import _view
from ..toolkit import command_safety, sandbox
from ..toolkit.mcp_tools import MCPClientManager
from ..toolkit.registry import ToolRegistry
from . import resources, tool_permission_controller


class ToolFailure(str):
    """区分实际错误和恰好以错误文案开头的文件内容。"""


SOURCES = {
    "plugin:system-interact": {"skill"},
    "plugin:system-core": {"list", "read", "glob", "grep", "scan_repo", "write", "edit", "multi_edit", "bash"},
    "plugin:system-web": {"websearch", "webfetch"},
}


def permitted(name: str) -> bool:
    settings = base_settings()
    if (settings.tool_toggles.value or {}).get(name, True) is not False:
        return True
    return (
        tool_permission_controller.resolve_tool_off_policy(
            name, None, settings.tool_permission_policy.value or {}, settings.tool_off_behavior.value or "deny"
        )
        == "ask"
    )


def read_scope(name, args, folder, host):
    """可复用的只读授权范围。工具仍在执行前重新检查注册项和宿主权限。"""
    if name in host:
        if name not in {"list", "read", "scan_repo", "glob", "grep"}:
            return None
        if (base_settings().tool_toggles.value or {}).get(name, True) is False:
            return None  # 关闭但配置为 ask 的工具必须单独询问。
    elif name not in {"list_files", "read_file"}:
        return None
    try:
        root = Path(folder).expanduser().resolve(strict=True)
        path = args.get("path") or "."
        if name in host:
            path = Path(os.path.expandvars(path)).expanduser()
        target = (root / path).resolve(strict=True)
        if not target.is_relative_to(root):
            return None
        # 目录内容搜索和多段 glob 可能沿子项中的链接读取其他目录。
        if name == "grep" and not target.is_file():
            return None
        if name == "glob" and any(char in args.get("pattern", "") for char in ("/", "\\")):
            return None
        return root
    except OSError, ValueError, TypeError:
        return None


def _approval_policy(name, args, folder, host, terminal):
    """免授权只省去 Bot 额外的确认，工具开关和宿主沙箱仍生效。"""
    if terminal:
        return terminal
    if name in {"ask_user", "ask_form"}:
        return "confirm"
    root = Path(folder).expanduser().resolve(strict=True)
    verdict = sandbox.sandbox_check_tool(name, args, workdir=root)
    if verdict != "allow":
        return verdict
    if (base_settings().tool_toggles.value or {}).get(name, True) is False:
        return "confirm" if permitted(name) else "deny"
    if name not in host and name in {"list_files", "read_file", "create_file"}:
        target = workspace_path(root, args["path"])
        return sandbox.check_path(root, str(target), "write" if name == "create_file" else "read")
    return "allow"


def terminal_policy(args, cwd):
    """allow 表示常规命令。终端不是只读工具，也不受起始目录限制。"""
    command = args.get("command")
    if not isinstance(command, str) or not command.strip():
        return "deny"
    verdict = sandbox.sandbox_check_tool("bash", args, workdir=cwd)
    risk = command_safety.classify_command_deep(command)
    if verdict == "deny" or risk == "block" or not permitted("bash"):
        return "deny"
    if (
        verdict != "allow"
        or risk != "safe"
        or sandbox.is_delete_command(command)
        or (base_settings().tool_toggles.value or {}).get("bash", True) is False
    ):
        return "confirm"
    return "allow"


def available(session: str):
    """单独的 Bot 会话也使用宿主过滤后的 schema，不能直接把整个注册表喂给模型。"""
    schemas = toolkit.get_builtin_tools_schema(session_id=session)
    entries = ToolRegistry.get_instance().snapshot()
    result = {}
    for schema in schemas:
        name = schema["function"]["name"]
        entry = entries.get(name)
        if (
            entry
            and entry.impl
            and entry.metadata.get("_plugin_root_kind") == "system"
            and name in SOURCES.get(entry.source, ())
            and permitted(name)
        ):
            result[name] = (schema, _view(entry))
    return result


def _request_identity(name, args, folder, host):
    """拒绝与失败去重只收紧重试，绝不用这个标识放行工具。"""
    if name in host and name == "bash":
        return args.get("command")
    if name in host and name in SOURCES["plugin:system-core"] and folder:
        # 相对 / 绝对路径和解释文案都可变；认准目标和实际参数。
        path = args.get("path") or "."
        if isinstance(path, str):
            try:
                target = os.path.normcase(os.path.abspath(Path(folder).expanduser() / Path(path).expanduser()))
            except OSError, RuntimeError, ValueError:
                return args
            return dict({k: v for k, v in args.items() if k != "description"}, path=str(target))
    return args


def _file_detail(name, args, cwd):
    # 目标始终排在正文之前，路径中的控制字符不能另起一行伪装成审批说明。
    path = args.get("path") or "."
    display = json.dumps(path, ensure_ascii=False)
    if isinstance(path, str):
        display = display[1:-1]
    title = f"工作目录  {cwd}\n目标路径  {display}"
    rest = {k: v for k, v in args.items() if k != "path"}
    if name == "write" and isinstance(rest.get("content"), str):
        content = rest.pop("content")
        if rest:
            title += "\n参数  " + json.dumps(rest, ensure_ascii=False)
        return f"{title}\n写入正文（{len(content):,} 字符）\n{content}"
    return title + ("\n参数  " + json.dumps(rest, ensure_ascii=False) if rest else "")


class Session:
    """每个成员独立使用一个执行器，保留本轮 read/grep 的快照供 edit 校验。"""

    def __init__(self, *, interactive=False):
        self.interactive = interactive
        self._approval_lock = RLock()
        self._executor_lock = Lock()
        self._terminal_order = {}
        self._executor = None
        self.cwd = None
        self.terminal_mode = "ask"
        self._granted_root = None
        self._refused = set()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        if self._executor:
            self._executor.cleanup()

    def plan_terminals(self, calls):
        """按模型顺序移交审批权。只等待前一项审批结束，不等待命令执行。"""
        self._terminal_order.clear()
        previous = None
        for call in calls:
            if call["name"] == "bash":
                ready = Event()
                self._terminal_order[call["id"]] = previous, ready
                previous = ready

    def _approve_terminal(self, args, cwd, detail, ask):
        disabled = "用户本轮已停用终端，请使用其他已启用的工具或根据已有结果回答"
        if self.terminal_mode == "off":
            return ToolFailure(disabled)
        policy = terminal_policy(args, cwd)
        if policy == "deny":
            return ToolFailure("命令无效或已被安全策略拦截")
        if policy == "allow" and self.terminal_mode == "granted":
            return None
        decision = ask("bash", detail, terminal=policy)
        if decision == "terminal-off":
            self.terminal_mode = "off"
            return ToolFailure(disabled)
        if decision is True:
            if terminal_policy(args, cwd) == "deny":
                return ToolFailure("命令已被安全策略拦截")
            return None
        if decision == "terminal-task" and policy == "allow":
            if terminal_policy(args, cwd) != "allow":
                return ToolFailure("终端权限已变更，请重新申请")
            self.terminal_mode = "granted"
            return None
        return ToolFailure("用户已拒绝")

    def invoke(self, cid, name, args, *, host, tools, workspace, folder, session, prompt, token, check_skill):
        """成员本次任务的授权只在本对象内有效。用户拒绝的相同参数不能重复申请。"""
        previous, ready = self._terminal_order.get(cid, (None, None))
        try:
            while previous is not None and not previous.wait(0.1):
                token.check_tool()
            return self._invoke(
                cid, name, args, host, tools, workspace, folder, session, prompt, token, check_skill, ready
            )
        finally:
            if ready is not None:
                ready.set()

    def _invoke(self, cid, name, args, host, tools, workspace, folder, session, prompt, token, check_skill, ready):
        if name not in {tool["function"]["name"] for tool in tools}:
            return ToolFailure("工具未授权"), (name, "")
        token.check_tool()
        identity = _request_identity(name, args, workspace if name in host else folder, host)
        signature = (name, json.dumps(identity, sort_keys=True, ensure_ascii=False))
        with self._approval_lock:
            if signature in self._refused:
                return ToolFailure("用户本轮已拒绝此操作，已跳过重复请求"), signature

        def ask(name, detail, *, terminal=None):
            with self._approval_lock:
                token.check_tool()
                if signature in self._refused:
                    return False
                return request(name, detail, terminal)

        def request(name, detail, terminal):
            policy = _approval_policy(name, args, workspace, host, terminal)
            if policy == "deny":
                raise ValueError("已被宿主安全策略拦截")
            scope = read_scope(name, args, workspace, host) if policy == "allow" else None
            if scope is not None and scope == self._granted_root:
                return True
            label = host[name][1].display_cn_name if name in host else name
            optional = self.interactive and policy == "allow"
            decision = prompt(name, detail, scope, label, terminal, optional)
            token.check_tool()
            if optional and decision == "auto":
                # 开关也能用于已经等待中的调用，唤醒后复核策略。
                current = terminal_policy(args, Path(workspace).resolve()) if terminal else None
                if _approval_policy(name, args, workspace, host, current) != "allow":
                    raise ValueError("工具权限已变更，请重新申请")
                return True
            if decision is False:
                self._refused.add(signature)
            if scope is not None and decision == "read-task":
                self._granted_root = scope
                return True
            return decision

        if name in host:
            output = self._execute_host(
                name,
                args,
                workspace,
                session,
                cid,
                host[name][1],
                ready,
                ask,
                token,
                check_skill,
            )
        else:
            output = _execute_local(name, args, tools, folder, ask, token)
        return output, signature

    def _execute_host(self, name, args, folder, session, call_id, entry, ready, ask, token, check_skill=None):
        cwd = Path(folder).expanduser().resolve(strict=True)
        if not cwd.is_dir():
            raise ValueError("工作目录不存在，请检查 Bot 设置")
        if name in SOURCES["plugin:system-core"] and name != "bash":
            detail = _file_detail(name, args, cwd)
        else:
            detail = f"工作目录  {cwd}\n" + json.dumps(args, ensure_ascii=False)
        if name == "bash":
            with self._approval_lock:
                if failure := self._approve_terminal(args, cwd, detail, ask):
                    return failure
            if ready is not None:
                ready.set()
        elif ask(name, detail) is not True:
            return ToolFailure("用户已拒绝")
        token.check()
        current = available(session).get(name)
        if not current or current[1] is not entry:
            return ToolFailure("工具未授权或已变更，请重新申请")
        if cwd != Path(folder).expanduser().resolve(strict=True) or self.cwd not in (None, cwd):
            raise ValueError("工作目录已变更，请重新发起任务")
        if name == "skill":
            if check_skill is None:
                return ToolFailure("未配置技能授权")
            check_skill(args, str(cwd))
        with self._executor_lock:
            if self._executor is None:
                self.cwd = cwd
                self._executor = resources.open_resources(workdir=str(cwd))
            elif self.cwd != cwd:
                raise ValueError("工作目录已变更，请重新发起任务")
        token.check_tool()
        registration = ToolRegistry.get_instance().get(name)
        if registration is None or _view(registration) is not entry:
            return ToolFailure("工具已更新，请重新申请")
        context = {"session_id": session, "_expected_entry": registration, "_cancelled": token.stopped.is_set}
        # 预执行钩子不得替换已经审批的目标或参数。
        approved = deepcopy(args)
        context["_runtime_target"] = lambda tool, params: tool == name and params == approved
        result = self._executor.bind(name, call_id=call_id, context=context)(args)
        token.check()
        if not result.success:
            return ToolFailure(f"工具无法执行：{result.error or result.content}")
        return str(result.content or "执行成功")


def workspace_path(folder, name):
    if not folder or Path(name).is_absolute():
        raise ValueError("只能使用工作目录内的相对路径")
    root = Path(folder).resolve(strict=True)
    path = (root / name).resolve()
    if not root.is_dir() or not path.is_relative_to(root):
        raise ValueError("路径不在工作目录内")
    return path


def _execute_local(name, args, tools, folder, ask, token):
    if name not in {s["function"]["name"] for s in tools} or not isinstance(args, dict):
        return ToolFailure("工具未授权或参数错误")
    if name == "ask_user":
        text = str(args["question"]).strip()
        if not text:
            return ToolFailure("请提供问题")
        options = args.get("options")
        if options:
            if (
                not isinstance(options, list)
                or not 2 <= len(options) <= 6
                or not all(isinstance(x, str) and 0 < len(x.strip()) <= 100 for x in options)
            ):
                return ToolFailure("请提供 2 至 6 个简短的文字选项")
            choices = [x.strip() for x in options]
            if len(set(choices)) != len(choices):
                return ToolFailure("选项不能重复")
            card = dict(text=text, choices=choices, multiSelect=args.get("multiSelect") is True)
            return ask(name, card) or ToolFailure("用户未回答")
        return ask(name, text) or ToolFailure("用户未回答")
    if name == "ask_form":
        labels = list(dict.fromkeys(s.strip() for s in str(args["labels"]).splitlines() if s.strip()))
        if not 1 <= len(labels) <= 6:
            raise ValueError("请输入一到六个字段")
        fields = [dict(id=f"f{i}", label=label) for i, label in enumerate(labels)]
        card = dict(title=str(args["title"]), view=dict(type="form", id="reply", fields=fields))
        return ask(name, card) or ToolFailure("用户未回答")
    if name in ("list_files", "read_file", "create_file"):
        path = workspace_path(folder, args["path"])
        content = args.get("text", "")
        if not ask(name, f"{path}\n\n{content}" if name == "create_file" else str(path)):
            return ToolFailure("用户已拒绝")
        token.check_tool()
        if workspace_path(folder, args["path"]) != path:
            raise ValueError("路径发生变化")
        if name == "list_files":
            return "\n".join(sorted(p.name for p in path.iterdir()))
        if name == "read_file":
            if not path.is_file() or path.stat().st_size > 1024**2:
                return ToolFailure("只能读取不超过 1 MB 的普通文本文件")
            return path.read_text(encoding="utf-8")
        with path.open("xb") as file:
            file.write(content.encode())
        return "已创建 " + path.name

    manager = MCPClientManager.get_instance()
    bound = manager.nested_target(name)
    if not bound or not ask(name, json.dumps(args, ensure_ascii=False, indent=2)):
        return ToolFailure("工具已断开或用户拒绝")
    token.check_tool()
    result = manager.call_tool_sync(name, args, expected=bound[1])
    return str(result.content) if result.success else ToolFailure(result.error or "MCP 调用失败")
