"""设置页的 MCP 连接生命周期。启动、恢复和模式保存均使用当前配置。"""

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy

from ..dependencies import base_settings, extensions_manager, mcp_authorization, mcp_sources
from ..toolkit import mcp_recovery, mcp_tools


# All settings windows update the same files. FIFO writes prevent lost mode changes during edits.
_writes = ThreadPoolExecutor(max_workers=1, thread_name_prefix="mcp-settings")


def _submit_write(operation, done, failure):
    def work():
        try:
            event = operation()
        except Exception:
            event = failure
        try:
            done(event)
        except RuntimeError:
            pass  # The originating view was disposed while the command was in flight.

    try:
        _writes.submit(work)
    except RuntimeError:
        done(failure)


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

    @classmethod
    def _state(cls, server, status, enabled):
        mode = cls.mode(server)
        state = status.get("state")
        if not enabled:
            return "global_off"
        if state == "auth_expired":
            return state
        if mode == "off":
            return "disabled"
        if mode == "auto" and status.get("ephemeral") and status.get("connected"):
            return "temporary"
        if state in ("disabled", None):
            return "waiting" if mode == "auto" else "disconnected"
        return state if state in ("connecting", "connected", "failed") else "disabled"

    def states_v1(self):
        enabled = self._enabled()
        statuses = self.statuses()
        rows = []
        for server in self._servers():
            name = server["name"]
            status = statuses.get(name, {})
            rows.append(
                {
                    "name": name,
                    "state": self._state(server, status, enabled),
                    "tools": status.get("tools", []) if enabled else [],
                }
            )
        return {"version": 1, "rows": rows}

    @staticmethod
    def credential_owner(server):
        return mcp_authorization.owner(server)

    @staticmethod
    def is_authorized(server):
        try:
            return bool(mcp_authorization.authorized(server))
        except Exception:
            return False

    @staticmethod
    def is_authorizing(server):
        """授权等待中（浏览器回调未到）：列表重渲染后按钮仍显示「中止」。"""
        try:
            return bool(mcp_authorization.authorizing(server))
        except Exception:
            return False

    @staticmethod
    def editable(server):
        return mcp_sources.user_source(server)

    @classmethod
    def row_v1(cls, server, status, enabled):
        # Never pass expanded commands, arguments, headers, environment or OAuth options to the list.
        cred = server.get("credential")
        oauth = (server.get("auth") or {}).get("type") == "oauth"
        return {
            "name": server["name"],
            "type": server.get("type") or "stdio",
            "icon_owner": mcp_sources.source_owner(server),
            "description": mcp_sources.server_description(server),
            "enabled": cls.mode(server) == "always",
            "onDemand": cls.mode(server) == "auto",
            "mode": cls.mode(server),
            "editable": cls.editable(server),
            "state": cls._state(server, status, enabled),
            "tools": list(status.get("tools") or []) if enabled and status.get("connected") else [],
            "authorized": cls.is_authorized(server) if oauth else None,
            "authorizing": cls.is_authorizing(server) if oauth else None,
            "credential": {
                "label": cred.get("label"),
                "placeholder": cred.get("placeholder"),
                "hasKeyPage": bool(mcp_recovery.key_page(server)),
            }
            if isinstance(cred, dict) and cred
            else None,
        }

    def index_v1(self):
        rows = []
        for server in self._servers():
            rows.append(
                {
                    "name": server["name"],
                    "_source": server.get("_source"),
                    "editable": self.editable(server),
                    "enabled": self.mode(server) == "always",
                    "credential": bool(server.get("credential")),
                }
            )
        return {"version": 1, "rows": rows}

    def key_page_v1(self, name):
        return mcp_recovery.key_page(self._server(name) or {})

    def catalog_v1(self):
        enabled = self._enabled()
        try:
            statuses = self.statuses()
        except Exception:
            statuses = {}
        rows = [self.row_v1(s, statuses.get(s["name"], {}), enabled) for s in self._servers()]
        return {"version": 1, "rows": rows, "enabled": enabled, "resident": sum(r["enabled"] for r in rows)}

    def editor_v1(self, name, source):
        server = self._server(name)
        if server and server.get("_source") == source and self.editable(server):
            return deepcopy(server)
        return None

    @staticmethod
    def save_editor_v1(original, source, fields):
        error = mcp_sources.save_editor(original, source, fields)
        return {"version": 1, "ok": not error, "error": error}

    def remove_v1(self, name, source):
        removed = bool(mcp_sources.remove_user_server(name, source))
        if removed:
            self.disconnect(name)
        return {"version": 1, "removed": removed}

    def submit_editor_v1(self, original, source, fields, done):
        draft = deepcopy(fields)
        _submit_write(
            lambda: self.save_editor_v1(original, source, draft),
            done,
            {"version": 1, "ok": False, "error": "未能保存 MCP 配置，请检查文件格式和写入权限"},
        )

    def submit_remove_v1(self, name, source, done):
        _submit_write(lambda: self.remove_v1(name, source), done, {"version": 1, "removed": False})

    def submit_modes_v1(self, changes, notify, done):
        pending = deepcopy(changes)
        if any(not isinstance(value, (tuple, list)) or len(value) != 2 for value in pending.values()):
            raise ValueError("缺少 MCP 配置来源")

        def apply():
            # A source may have been replaced while this request waited behind an editor save.
            source = self._sources()
            if hasattr(source, "invalidate_mcp_cache"):
                source.invalidate_mcp_cache()
            return {"version": 1, "failed": self.set_modes(pending, notify)}

        _submit_write(apply, done, {"version": 1, "failed": list(pending)})

    def valid_recovery(self, name, recovery):
        return recovery.valid(self._server(name))

    @staticmethod
    def _oauth_target(server):
        if not server or (server.get("auth") or {}).get("type") != "oauth":
            return None
        if not mcp_authorization.owner(server):
            return None
        return str(mcp_recovery.fingerprint(server))

    def oauth_target_v1(self, name):
        return self._oauth_target(self._server(name))

    def oauth_v1(self, name, action, revision, notify):
        """Re-read the target after confirmation. Only the host supplies the endpoint and OAuth options."""
        server = self._server(name)
        if not revision or revision != self._oauth_target(server):
            return False
        if action == "cancel":
            return mcp_authorization.cancel(server)

        def finish(_, ok, message, cancelled=False):
            notify(
                {
                    "version": 1,
                    "name": name,
                    "action": action,
                    "revision": revision,
                    "ok": bool(ok),
                    "error": message,
                    "cancelled": bool(cancelled),
                }
            )

        if action == "authorize":
            return mcp_authorization.authorize(server, finish)
        if action == "revoke_confirmed":
            self.disconnect(name)
            return mcp_authorization.revoke_confirmed(server, finish)
        return False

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
