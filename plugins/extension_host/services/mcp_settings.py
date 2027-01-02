"""MCP 来源和写入策略。连接、凭据授权与进程控制各走原有能力。"""

from pathlib import Path
from urllib.parse import urlsplit

from . import _manager


def source_owner(data):
    source = str(data.get("_source") or "").replace("\\", "/")
    return Path(source).parent.name if source.endswith(".json") else ""


def user_source(data):
    return not str(data.get("_source") or "").endswith(".json") or source_owner(data) == "user-custom"


def connection_mode(data):
    if data.get("enabled", True):
        return "always"
    return "auto" if data.get("onDemand") is True else "off"


def server_description(data):
    """Web 行不包含命令行参数、凭据、查询串、路径或内联认证。"""
    if data.get("type", "stdio") == "stdio":
        command = str(data.get("command") or "").strip()
        return Path(command.replace("\\", "/")).name if command and not any(c.isspace() for c in command) else "stdio"
    try:
        parts = urlsplit(str(data.get("url") or ""))
        return parts.hostname or ""
    except ValueError:
        return ""


def _current(manager):
    manager.invalidate_mcp_cache()
    return {row["name"]: row for row in manager.get_mcp_servers()}


def save_editor(original_name, source, data):
    """接收表单意图，不信任提交数据中的文件路径或可编辑标记。"""
    name = data.get("name")
    if not isinstance(name, str) or not name.strip():
        return "请输入服务器名称"
    pm = _manager()
    rows = _current(pm)
    if name != original_name and name in rows:
        return "已存在同名服务器，请换一个名称"
    payload = {k: v for k, v in data.items() if not k.startswith("_")}
    if original_name:
        prior = rows.get(original_name)
        if not prior or prior.get("_source") != source or not user_source(prior):
            return "服务器来源已变化，请重新打开后编辑"
        if source:
            payload["_source"] = source
        for key in ("enabled", "onDemand"):
            if key in prior:
                payload[key] = prior[key]
        for key in ("auth", "credential"):
            if prior.get(key) and not payload.get(key):
                payload[key] = prior[key]
        saved = pm.update_mcp_server(original_name, payload)
    else:
        saved = pm.add_mcp_server(name, payload)
    return "未能保存 MCP 配置，请检查文件格式和写入权限" if saved is False else ""


def remove_user_server(name, source):
    pm = _manager()
    current = _current(pm).get(name)
    if not current or not source or current.get("_source") != source or not user_source(current):
        return False
    pm.remove_mcp_server(name)
    return _current(pm).get(name, {}).get("_source") != source


def apply_modes(tasks, *, global_on):
    """按服务返回局部更新结果。只写两项偏好，拒绝无效模式，不启动进程。"""
    pm = _manager()
    rows = _current(pm)
    results = []
    for name, (mode, expected_source) in tasks.items():
        prior = rows.get(name)
        if not prior or prior.get("_source") != expected_source:
            results.append((name, "failed"))
            continue
        if type(mode) is not bool and mode not in ("always", "auto", "off"):
            raise ValueError("连接模式无效")
        enabled = mode is True or mode == "always"
        fields = {"enabled": enabled, "onDemand": mode == "auto"}
        if pm.update_mcp_server(name, {"_source": prior.get("_source", ""), **fields}) is False:
            results.append((name, "failed"))
        else:
            results.append((name, "connect" if enabled and global_on else "disconnect"))
    return results
