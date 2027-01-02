"""设置页的 MCP 连接生命周期。启动、恢复和模式保存均使用当前配置。"""

from ..dependencies import base_settings, extensions_manager
from ..toolkit import mcp_recovery, mcp_tools


class ConnectionSettings:
    def __init__(self, clients=None, settings=base_settings, sources=extensions_manager):
        self._clients = clients or (lambda: mcp_tools.MCPClientManager.get_instance())
        self._settings = settings
        self._sources = sources

    def _servers(self):
        source = self._sources()
        return source.get_mcp_servers() if source.is_initialized() else []

    def _server(self, name):
        return next((s for s in self._servers() if s.get("name") == name), None)

    def _enabled(self):
        return bool(self._settings().mcp_enabled.value)

    def statuses(self):
        """只投影列表需要的字段，连接、错误详情与恢复对象留在后端。"""
        enabled = self._enabled()
        return {
            row["name"]: {
                "state": row.get("state"),
                "connected": bool(row.get("connected")),
                "ephemeral": bool(row.get("ephemeral")),
                "tools": list(row.get("tools") or []) if enabled and row.get("connected") else [],
            }
            for row in self._clients().get_status()
        }

    @staticmethod
    def mode(server):
        if server.get("enabled", True):
            return "always"
        return "auto" if server.get("onDemand") is True else "off"

    def reconnect(self, notify):
        if not self._enabled():
            return
        servers = self._servers()
        clients = self._clients()
        for index in mcp_tools.settings_reconnect_indices(servers, clients.get_status(), True):
            server = servers[index]
            clients.connect_server_background(server["name"], server, on_done=notify)

    def set_enabled(self, enabled, notify):
        if type(enabled) is not bool:
            raise ValueError("无效 MCP 开关")
        cfg = self._settings()
        cfg.set(cfg.mcp_enabled, enabled, save=True)
        if enabled:
            self.reconnect(notify)
        else:
            self._clients().disconnect_all_background()

    def set_modes(self, changes, notify):
        """仅提交模式字段，禁止把已展开的命令和环境变量写回。"""
        servers = {s["name"]: s for s in self._servers()}
        failed = []
        for name, mode in changes.items():
            previous = servers.get(name)
            if isinstance(mode, (tuple, list)) and len(mode) == 2:
                mode, expected_source = mode
                if not previous or previous.get("_source") != expected_source:
                    failed.append(name)
                    continue
            if type(mode) is bool:
                mode = "always" if mode else "off"
            if not previous or mode not in ("always", "auto", "off"):
                failed.append(name)
                continue
            fields = {"enabled": mode == "always", "onDemand": mode == "auto"}
            patch = {"_source": previous.get("_source", ""), **fields}
            if self._sources().update_mcp_server(name, patch) is False:
                failed.append(name)
            elif fields["enabled"] and self._enabled():
                self._clients().connect_server_background(name, {**previous, **fields}, on_done=notify)
            else:
                self.disconnect(name)
        return failed

    def refresh_authorization(self, name, notify):
        if not self._enabled():
            return False
        server = self._server(name)
        if not server or self.mode(server) != "always":
            return False
        self._clients().connect_server_background(name, server, on_done=notify)
        return True

    def disconnect(self, name):
        self._clients().disconnect_server_background(name)

    def probe(self):
        if self._enabled():
            self._clients().probe_servers_background()

    def clear_probe(self, name):
        self._clients().clear_probe(name)

    def resume(self, name, recovery, notify):
        import threading

        def work():
            try:
                if not self._enabled() or not recovery.valid(self._server(name)):
                    return
                ok, message = self._clients().enable_ephemeral(name, recovery=recovery)
            except Exception:
                ok, message = False, "自动重连失败，请检查服务状态。"
            try:
                notify(name, ok, "" if ok else str(message))
            except RuntimeError:
                pass  # 视图已销毁

        threading.Thread(target=work, name="mcp-recovery", daemon=True).start()

    def begin_shutdown(self):
        clients = self._clients()
        clients.begin_shutdown()
        return clients.shutdown

    @staticmethod
    def plugin_unloaded(plugin_name):
        from ..runtime.local_mcp_gateway import get_gateway

        if gateway := get_gateway(create=False):
            gateway.unregister_plugin(plugin_name)

    key_page = staticmethod(mcp_recovery.key_page)
    settings_usage_snapshot = staticmethod(mcp_tools.settings_usage_snapshot)
    MCPState = mcp_tools.MCPState

    @staticmethod
    def get_credential(plugin, name):
        return mcp_tools.get_credential(plugin, name)

    @staticmethod
    def set_credential(plugin, name, value):
        return mcp_tools.set_credential(plugin, name, value)
