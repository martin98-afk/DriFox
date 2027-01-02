"""MCP 设置页的凭据归属、异步授权与撤销。只向页面投递状态。"""

import threading
from pathlib import PurePosixPath


def owner(server):
    source = str(server.get("_source") or "").replace("\\", "/")
    path = PurePosixPath(source)
    if not source.endswith(".json") or ".." in path.parts:
        return ""
    return path.parent.name


def _manager():
    from . import McpOAuthManager

    return McpOAuthManager.get_instance()


def authorized(server):
    plugin = owner(server)
    name = server.get("name")
    return bool(plugin and name and _manager().has_token(plugin, name))


def cancel(server):
    plugin = owner(server)
    name = server.get("name")
    return bool(plugin and name and _manager().cancel(plugin, name))


def _submit(server, done, *, revoke):
    plugin = owner(server)
    name = server.get("name")
    auth = server.get("auth") or {}
    url = server.get("url")
    if not plugin or not name or not isinstance(auth, dict) or auth.get("type") != "oauth":
        return False
    if not revoke and not url:
        return False
    options = {key: auth.get(key) for key in ("type", "client_name", "scope", "token_endpoint_auth_method")}

    def work():
        cancelled = False
        try:
            if revoke:
                ok = bool(_manager().revoke(plugin, name))
                message = "" if ok else "凭证清除失败，请查看日志"
            else:
                result = _manager().authorize(plugin, name, url, options)
                ok = result.status == "done"
                cancelled = result.status == "cancelled"
                message = "" if ok or cancelled else "授权未完成，请检查服务配置。"
        except Exception:
            ok, message = False, "凭证清除失败" if revoke else "授权失败，请检查服务配置。"
        try:
            if revoke:
                done(name, ok, message)
            else:
                done(name, ok, message, cancelled)
        except RuntimeError:
            pass  # 窗口已关闭，Qt 信号不再可用。

    try:
        threading.Thread(target=work, name="mcp-oauth", daemon=True).start()
    except RuntimeError:
        return False
    return True


def authorize(server, done):
    return _submit(server, done, revoke=False)


def revoke_confirmed(server, done):
    return _submit(server, done, revoke=True)
