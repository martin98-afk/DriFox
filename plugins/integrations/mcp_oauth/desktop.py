"""MCP 设置页的凭据归属、异步授权与撤销。只向页面投递状态。"""

import threading
from pathlib import PurePosixPath

# 同一 server 的授权只回调一次：重复点击时最新界面的回调接管结果，
# 避免多个等待线程各自弹一次「授权成功 / 授权失败」。
_lock = threading.Lock()
_latest_done = {}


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


def authorizing(server):
    """是否正有授权会话在等待浏览器回调（设置页重渲染后据此显示「中止」）。"""
    plugin = owner(server)
    name = server.get("name")
    if not plugin or not name:
        return False
    try:
        session = _manager().get_session(plugin, name)
    except Exception:
        return False
    return bool(session is not None and session.status == "pending")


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
    key = (plugin, name)
    if not revoke:
        with _lock:
            _latest_done[key] = done

    def work():
        cancelled = False
        result = None
        try:
            if revoke:
                ok = bool(_manager().revoke(plugin, name))
                message = "" if ok else "凭证清除失败，请查看日志"
            else:
                # 已有进行中的授权时，manager 会重新打开授权页并等待该会话收尾，
                # 这里拿到的是它的真实终态（而不是立刻返回 pending 被当成失败）。
                result = _manager().authorize(plugin, name, url, options)
                ok = result.status == "done"
                cancelled = result.status == "cancelled"
                if ok or cancelled:
                    message = ""
                elif result.status == "pending":
                    message = "授权仍在等待浏览器完成，请重新点击授权。"
                else:
                    message = result.error or "授权未完成，请检查服务配置。"
        except Exception:
            ok, message = False, "凭证清除失败" if revoke else "授权失败，请检查服务配置。"
        if revoke:
            try:
                done(name, ok, message)
            except RuntimeError:
                pass  # 窗口已关闭，Qt 信号不再可用。
            return
        with _lock:
            if result is not None and getattr(result, "_reported", False):
                return
            if result is not None:
                result._reported = True
            callback = _latest_done.pop(key, done)
        try:
            callback(name, ok, message, cancelled)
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
