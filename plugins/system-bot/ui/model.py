"""模型选择在 Qt 线程完成。每次流调用独占连接，协议由宿主决定。"""

import base64
import json
from collections.abc import Callable
from contextlib import ExitStack, suppress
from dataclasses import replace
from pathlib import Path
from threading import Event, Lock, Thread
from typing import Any

from drifox_zero.sdk import caps_for, use

from .store import uid

mcp_clients = use("service.tool_runtime:mcp_clients")
model_adapter_registry = use("service.conversation_engine:model_adapter_registry")
pipeline = use("service.conversation_engine:pipeline")
serializer_registry = use("service.conversation_engine:serializer_registry")
transport_registry = use("service.conversation_engine:transport_registry")


def capability(name: str) -> Callable[..., Any]:
    value = caps_for(name, plugin="system-bot", surface="ui")
    if not callable(value):
        raise ValueError(f"DriFox 暂时无法提供 {name}")
    return value


def resolve(bot):
    query = bot.get("modelKey")
    config = dict((capability("model.config_for")(query) if query else capability("model.config")()) or {})
    if not config.get("模型名称") or not config.get("API_URL"):
        raise ValueError(f"请为 {bot['name']} 选择可用的聊天模型")
    level = bot.get("thinkingLevel")
    if level in ("low", "medium", "high", "off"):
        config["思考模式"] = level != "off"
        if level != "off":
            config["思考等级"] = level
    return config


class ToolFailure(str):
    """区分实际错误和恰好以错误文案开头的文件内容。"""


class Stopped(Exception):
    pass


class ToolsDisabled(ValueError):
    """用户在审批时转为仅对话，未执行的请求按取消记录。"""


class Cancellation:
    def __init__(self):
        self.stopped = Event()
        self.tools_off = Event()
        self.lock = Lock()
        self.resources = []

    def check(self):
        if self.stopped.is_set():
            raise Stopped()

    def check_tool(self):
        self.check()
        if self.tools_off.is_set():
            raise ToolsDisabled("用户已转为仅对话，跳过本轮剩余工具")

    def track(self, stack, resource):
        def release():
            with self.lock:
                if resource not in self.resources:
                    return
                self.resources.remove(resource)
            with suppress(Exception):
                resource.close()

        with self.lock:
            self.resources.append(resource)
        stack.callback(release)
        if self.stopped.is_set():
            release()
            raise Stopped()
        return resource

    def stop(self):
        self.stopped.set()
        with self.lock:
            resources, self.resources = self.resources, []

        def close():
            for item in reversed(resources):
                with suppress(Exception):
                    item.close()

        if resources:
            Thread(target=close, daemon=True).start()


def stream(config, messages, tools, session, token):

    from drifox_zero.sdk import (
        ProtocolFlags,
        SerializeContext,
        build_openai_client,
        resolve_extra_headers,
        resolve_model_capabilities,
        resolve_transport_target,
    )

    adapter = model_adapter_registry.ModelAdapterRegistry.get_instance().resolve(config)
    flags = adapter.protocol_flags(config) if adapter else ProtocolFlags()
    target = resolve_transport_target(config, flags)
    transport = (
        transport_registry.TransportRegistry.get_instance().resolve(target)
        if isinstance(target, str) or target is None
        else target
    )
    if transport is None or (isinstance(target, str) and target != transport.id):
        raise ValueError("所选模型的传输插件未加载")
    projected = pipeline.ContextPipeline().project_for_send(messages, config).messages
    api = None
    if transport.id != "openai_responses":
        vision = bool(resolve_model_capabilities(config).get("supports_vision", True))
        ctx = SerializeContext(supports_vision=vision, flags=replace(flags, use_responses_api=False))
        api = (
            serializer_registry.SerializerRegistry.get_instance()
            .resolve(flags.serializer_id)
            .serialize(projected, ctx)
            .messages
        )
    key = config.get("API_KEY") or ""
    headers = {}
    if config.get("认证方式") == "bce":
        headers["Authorization"] = "Basic " + base64.b64encode(f"{key}:{key}".encode()).decode()
    headers.update(resolve_extra_headers(config, session) or {})
    token.check()
    with ExitStack() as stack:
        client = None
        if transport.id != "anthropic_messages":
            client = token.track(stack, build_openai_client(api_key=key, base_url=config["API_URL"], timeout=120))
        response = transport.create_stream(
            llm_config=config,
            messages=projected,
            tools=tools or None,
            auth_headers=headers or None,
            api_messages=api,
            client=client,
        )
        token.track(stack, response)
        for event in response:
            token.check()
            yield event


def schema(name, description, *fields):
    params = dict(type="object", properties={f: {"type": "string"} for f in fields}, required=list(fields))
    return dict(type="function", function=dict(name=name, description=description, parameters=params))


def mcp_schemas():

    return {s["function"]["name"]: s for s in mcp_clients().get_tool_schemas()}


def allowed_tools(bot, folder):
    tools = []
    if bot.get("questions"):
        tools.append(schema("ask_user", "需要用户补充信息时提出问题", "question"))
        tools.append(schema("ask_form", "用表单向用户提问，labels 为换行分隔的字段名称，最多六个", "title", "labels"))
    if folder and bot.get("files"):
        tools.extend(
            [
                schema("list_files", "列出工作目录内的文件，使用相对路径", "path"),
                schema("read_file", "读取工作目录内的 UTF-8 文件", "path"),
                schema("create_file", "在工作目录内新建文本文件，不覆盖已有文件", "path", "text"),
            ]
        )
    if bot.get("mcp"):
        known = mcp_schemas()
        tools.extend(known[n] for n in bot["mcp"] if n in known)
    return tools


def file_stamp(path):
    if path.is_file():
        st = path.stat()
        return [st.st_mtime_ns, st.st_size]
    return None


def workspace_path(folder, name):
    if not folder or Path(name).is_absolute():
        raise ValueError("只能使用工作目录内的相对路径")
    root = Path(folder).resolve(strict=True)
    path = (root / name).resolve()
    if not root.is_dir() or not path.is_relative_to(root):
        raise ValueError("路径不在工作目录内")
    return path


def execute(name, args, tools, folder, ask, token):
    if name not in {s["function"]["name"] for s in tools} or not isinstance(args, dict):
        return ToolFailure("工具未授权或参数错误")
    if name == "ask_user":
        return ask(name, str(args["question"])) or ToolFailure("用户未回答")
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

    manager = mcp_clients()
    bound = manager.nested_target(name)
    if not bound or not ask(name, json.dumps(args, ensure_ascii=False, indent=2)):
        return ToolFailure("工具已断开或用户拒绝")
    token.check_tool()
    result = manager.call_tool_sync(name, args, expected=bound[1])
    return str(result.content) if result.success else ToolFailure(result.error or "MCP 调用失败")


class Calls:
    """兼容仅首块携带 ID、后续只带 index 和一次性交付完整参数的传输器。"""

    def __init__(self):
        self._rows: dict[str, dict[str, Any]] = {}
        self.indices = {}
        self._pieces = {}

    @property
    def rows(self):
        # 只在消费调用时合并分片。读取中间状态后仍可继续追加或由完整参数覆盖。
        for key, parts in self._pieces.items():
            self._rows[key]["function"]["arguments"] = "".join(parts)
        self._pieces.clear()
        return self._rows

    def add(self, event):
        key = event.tool_call_id or self.indices.get(event.index)
        if not key:
            key = uid()
        self.indices[event.index] = key
        row = self._rows.get(key)
        if row is None:
            self._rows[key] = dict(id=key, type="function", function=dict(name="", arguments=""))
            row = self._rows[key]
        if event.name:
            row["function"]["name"] = event.name
        if event.thought_signature:
            row["thought_signature"] = event.thought_signature
        if event.type == "tool_args_delta":
            parts = self._pieces.get(key)
            if parts is None:
                parts = self._pieces[key] = [row["function"]["arguments"]]
            parts.append(event.text)
        elif event.type == "tool_call_done" and event.arguments:
            self._pieces.pop(key, None)
            row["function"]["arguments"] = event.arguments
