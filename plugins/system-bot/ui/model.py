"""模型选择在 Qt 线程完成。每次流调用独占连接，协议由宿主决定。"""

from collections.abc import Callable
from contextlib import suppress
from threading import Event, Lock, Thread
from typing import Any

from drifox_zero.sdk import caps_for, use

mcp_clients = use("service.tool_service:mcp_clients")
requests = use("service.model_service:tool_requests")
scoped = use("service.tool_service:scoped")


def capability(name: str) -> Callable[..., Any]:
    value = caps_for(name, plugin="system-bot", surface="ui")
    if not callable(value):
        raise ValueError(f"DriFox 暂时无法提供 {name}")
    return value


def _host_default():
    with suppress(ValueError):
        config = capability("model.config")() or {}
        if config.get("模型名称") and config.get("API_URL"):
            return config
    # 首次进入 Bot 时，宿主可能还没有当前会话。只沿用当前或唯一聊天供应商。
    providers = [p for p in (capability("provider.list")() or []) if p.get("capability_type", "chat") == "chat"]
    preferred = [p for p in providers if p.get("is_current")] or providers
    if len(preferred) != 1 or not (provider := preferred[0].get("id")):
        return {}
    models = capability("model.enumerate")(provider) or []
    current = [m for m in models if m.get("is_current")]
    if len(current) == 1 and (name := current[0].get("name")):
        return capability("model.config_for")(f"{provider}:{name}") or {}
    # 动态供应商可能只有已保存的模型名，还未同步下拉列表。
    with suppress(ValueError):
        saved = capability("model.config_for")(provider) or {}
        if saved.get("模型名称") and saved.get("API_URL"):
            return saved
    if len(models) == 1 and (name := models[0].get("name")):
        return capability("model.config_for")(f"{provider}:{name}") or {}
    return {}


def resolve(bot):
    query = bot.get("modelKey")
    config = dict((capability("model.config_for")(query) if query else _host_default()) or {})
    if not config.get("模型名称") or not config.get("API_URL"):
        raise ValueError(f"请为 {bot['name']} 选择可用的聊天模型")
    level = bot.get("thinkingLevel")
    if level in ("low", "medium", "high", "off"):
        config["思考模式"] = level != "off"
        if level != "off":
            config["思考等级"] = level
    return config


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
    return requests.stream(config, messages, tools, session, token)


def schema(name: str, description: str, *fields: str, **optional: dict[str, Any]) -> dict[str, Any]:
    properties = {f: {"type": "string"} for f in fields} | optional
    params = dict(type="object", properties=properties, required=list(fields))
    return dict(type="function", function=dict(name=name, description=description, parameters=params))


def mcp_schemas():

    return {s["function"]["name"]: s for s in mcp_clients().get_tool_schemas()}


def allowed_tools(bot, folder):
    tools = []
    if bot.get("questions"):
        question = schema(
            "ask_user",
            "仅在确实缺少信息时提问。可提供 2 至 6 个简短选项，允许多选时设 multiSelect。",
            "question",
            options=dict(type="array", items=dict(type="string", maxLength=100), minItems=2, maxItems=6),
            multiSelect=dict(type="boolean"),
        )
        tools.append(question)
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
    return scoped.workspace_path(folder, name)
