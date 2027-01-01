"""应用基础服务在窗口上下文中的能力。"""

from __future__ import annotations

from typing import Any

from loguru import logger

from . import plugin_host
from ..utils.info_bar_guard import post_to_main


def _ui_events(host: Any, ctx: Any):
    """UI 事件总线的订阅 / 发布（订阅随插件卸载自动退订）。"""

    def api() -> dict:
        from ..infra.ui_event_bus import UIEventBus

        bus = UIEventBus.get_instance()

        def subscribe(event: str, callback):
            from drifox_zero.capabilities.providers._subscriptions import listen_bus

            listen_bus(ctx, "ui.events", bus, event, callback)
            return True

        def publish(event: str, **payload):
            bus.publish(event, **payload)

        return {"subscribe": subscribe, "publish": publish}

    return api


def _plugin_control(host: Any, ctx: Any = None):
    """插件启停 / 重载控制（含 watcher 抑制）。"""
    scope = getattr(ctx, "scope", None)

    def api() -> dict:
        from ..dependencies import extensions_host

        def reload(name: str, action=None, *, wait=True, timeout=25.0) -> bool:
            from ..dependencies import host_service

            return plugin_host.dispatch_control(
                ctx,
                lambda: host_service().reload_plugin_targeted(name, action=action),
                wait=wait,
                timeout=timeout,
            )

        def reload_ui(name: str, *, timeout=15.0) -> bool:
            from ..dependencies import extensions_manager, frontend_plugins

            def apply():
                plugin = extensions_manager().get_plugin(name)
                return bool(plugin and plugin.has_component("ui") and frontend_plugins.reload(name, plugin.path))

            return bool(frontend_plugins) and plugin_host.dispatch_control(ctx, apply, wait=True, timeout=timeout)

        def unload_ui(name: str, *, timeout=15.0) -> bool:
            from ..dependencies import frontend_plugins

            return not frontend_plugins or plugin_host.dispatch_control(
                ctx, lambda: frontend_plugins.unload(name), wait=True, timeout=timeout
            )

        def stop_gateways(name: str, *, wait=False) -> None:
            from ..dependencies import gateway_platform_registry
            from ..infra.ui_event_bus import UIEventBus

            UIEventBus.get_instance().publish(
                "plugin.component.stopping", component="gateways", plugin_name=name, wait=wait
            )
            gateway_platform_registry.GatewayPlatformRegistry.get_instance().unregister_source(f"plugin:{name}")

        return {
            "suppress_watcher": lambda duration=180.0: extensions_host.suppress_plugin_watcher(
                duration, scope=scope, check_access=getattr(ctx, "check_access", None)
            ),
            "resume_watcher": lambda: extensions_host.resume_plugin_watcher(scope=scope),
            "reload": reload,
            "reload_ui": reload_ui,
            "unload_ui": unload_ui,
            "stop_gateways": stop_gateways,
            "dependencies": lambda plugin="": ctx.registry.dependency_snapshot(plugin),
            "runtime": lambda plugin="": ctx.registry.runtime_snapshot(plugin),
        }

    return api


def _plugin_read(host: Any):
    """已安装插件列表 / 元数据查询。"""

    def api() -> dict:
        from ..dependencies import extensions_manager

        pm = extensions_manager()
        return {
            "get": pm.get_plugin,
            "list": pm.list_plugins,
            "enabled": pm.get_enabled_plugins,
            "is_enabled": pm.is_enabled,
        }

    return api


def _plugin_deps(host: Any, ctx: Any):
    """查询本插件依赖安装状态（只读；安装仍由插件市场流程负责）。"""
    plugin_name = _plugin_name_of(ctx)

    def status() -> dict:
        if not plugin_name:
            return {"ok": False, "missing": [], "issues": []}
        try:
            from pathlib import Path

            from drifox_zero.deps_loader import describe_dep_issues, missing_pip_deps
            from ..dependencies import extensions_manager

            info = extensions_manager().get_plugin(plugin_name)
            if info is None:
                return {"ok": False, "missing": [], "issues": ["插件未安装"]}
            plugin_dir = Path(str(getattr(info, "path", "") or ""))
            manifest = dict(getattr(info, "manifest", {}) or {})
            missing = list(missing_pip_deps(plugin_dir, manifest) or [])
            issues = list(describe_dep_issues(plugin_dir, manifest) or [])
            return {"ok": not missing and not issues, "missing": missing, "issues": issues}
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[Capability] plugin.deps 查询失败（{plugin_name}）: {e}")
            return {"ok": False, "missing": [], "issues": [str(e)]}

    return status


def _state_kv(host: Any):
    """窗口级 KV：插件自己的沙箱，不触达宿主状态。"""
    kv = getattr(host, "_cap_kv", None)
    if kv is None:
        kv = {}
        host._cap_kv = kv
    return {
        "get": kv.get,
        "set": lambda k, v: kv.__setitem__(k, v),
        "delete": lambda k: kv.pop(k, None),
    }


def _plugin_log(host: Any, ctx: Any):
    """插件专属 logger：name 恒为 ``plugin.<插件名>``，便于按插件分离日志。

    - 记录名带 ``plugin.`` 前缀 → logging_setup 的 LOG_ROUTES 把它路由进
      plugins.log（无论插件从哪个模块/线程调用，都归到插件日志文件）
    - 同时 bind(plugin=...) 保留在 record["extra"]，便于按插件名精确定位
    - 保持 loguru 原生级别语义：插件用 .info() 就按 INFO 落盘
      （打包版 sink 级别是 INFO，.debug() 会被过滤——诊断请用 .info()）
    """
    name = ctx.plugin or "(builtin)"
    base = logger.bind(plugin=name)
    return base.patch(lambda r: r.update(name=f"plugin.{name}"))


def _cache_purge(host: Any):
    """显式释放各工作线程的会话缓存，并通知已安装的前端释放渲染缓存。"""

    def purge() -> bool:
        try:
            from ..dependencies import appearance
            from ..infra.token_estimator import clear_session_token_caches

            clear_session_token_caches(all_threads=True)
            if appearance and (clear := getattr(appearance, "clear_render_caches", None)):
                clear()
            return True
        except Exception as e:
            logger.warning(f"[Capability] 清理进程内缓存失败: {e}")
            return False

    return purge


def _config_read(host: Any):
    """按 key 读主程序配置项（非敏感标量）。

    刻意**不**返回整个 Settings 对象：那等于把 model.config 才该给的明文密钥
    一起交出去。按 key 取，调用方只能拿到它显式要的那一项。

    密钥类字段（api_key / token 之类）一律拒绝，插件要密钥走 model.config。
    """

    _SECRET_HINTS = ("key", "token", "secret", "password", "credential")

    def read(key: str, default: Any = None) -> Any:
        if not key:
            return default
        lowered = key.lower()
        if any(h in lowered for h in _SECRET_HINTS):
            logger.warning(f"[Capability] config.read 拒绝密钥类字段: {key}")
            return default
        try:
            from ..utils.config import Settings

            s = Settings.get_instance()
            item = getattr(s, key, None)
            if item is None:
                return default
            value = getattr(item, "value", item)
            return default if value is None else value
        except Exception as e:
            logger.debug(f"[Capability] config.read 取 {key} 失败: {e}")
            return default

    return read


def _config_write(host: Any):
    """按 key 写主程序配置项（仅已声明项；密钥类字段一律拒绝）。

    只认 Settings 上的具名 ConfigItem：插件能改的范围与「界面里存在的开关」
    一致，写不进从未声明的字段。密钥类字段与 config.read 同口径拒绝（密钥
    走 model.config 的写路径不存在，也不该存在）。
    """

    _SECRET_HINTS = ("key", "token", "secret", "password", "credential")

    def write(key: str, value: Any, save: bool = True) -> bool:
        # 接管授权和人工覆盖记录只能由能力管理写入。
        if not key or key in {"ai_capability_management", "ai_capability_state"}:
            return False
        if any(h in key.lower() for h in _SECRET_HINTS):
            logger.warning(f"[Capability] config.write 拒绝密钥类字段: {key}")
            return False
        try:
            from ..utils.config import Settings

            s = Settings.get_instance()
            item = getattr(s, key, None)
            if item is None or not hasattr(item, "value"):
                logger.warning(f"[Capability] config.write 未声明的配置项: {key}")
                return False
            item.value = value
            if save:
                s.save()
            return True
        except Exception as e:
            logger.warning(f"[Capability] config.write 写 {key} 失败: {e}")
            return False

    return write


def _storage_data_dir(host: Any):
    """插件持久化数据根目录（<app_data>，与 tool_core 同实现）。

    只给根目录不给插件专属目录：provider 全局共享、_call 不传插件名，
    per-plugin 隔离没有现成机制。插件自拼 plugin_data/<name>/。
    """
    from ..utils.app_paths import get_app_data_dir

    return get_app_data_dir()


def _plugin_name_of(ctx: Any) -> str:
    return str(getattr(ctx, "plugin", "") or "")


def _self_managed_keys(plugin_name: str) -> set[str]:
    """配置键由当前插件的有效清单决定，不能由调用参数补充。"""
    from ..dependencies import extensions_manager

    info = extensions_manager().get_plugin(plugin_name)
    keys = info.manifest.get("config_keys") if info is not None else None
    if not isinstance(keys, list):
        return set()
    return {key for key in keys if isinstance(key, str) and key.strip()}


def _plugin_config_read(host: Any, ctx: Any):
    """读本插件自己的配置（环境变量 → 存储值 → config_schema 默认）。"""
    plugin_name = _plugin_name_of(ctx)

    def read(key: str = "", default: Any = None) -> Any:
        if not plugin_name:
            return {} if not key else default
        try:
            from ..dependencies import plugin_config_store

            store = plugin_config_store.PluginConfigStore()
            if key:
                value = store.get(plugin_name, key)
                return default if value is None else value
            values = store.effective_values(plugin_name)
            if not values:
                # schema 未注册（插件刚装/加载时序早于 PluginManager 注册）：
                # 退回存储原始值，别让消费方把「读不到 schema」当成「用户没配置」
                return store.stored_values(plugin_name)
            missing_keys = _self_managed_keys(plugin_name) - values.keys()
            if missing_keys:
                raw = store.stored_values(plugin_name)
                values.update({k: raw[k] for k in missing_keys if k in raw})
            return values
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[Capability] plugin.config.read 失败（{plugin_name}）: {e}")
            return {} if not key else default

    return read


def _plugin_config_write(host: Any, ctx: Any):
    """仅合并写入自身 schema 字段和清单显式声明的自管键。批量写先校验全部键。"""
    plugin_name = _plugin_name_of(ctx)

    missing = object()

    def write(key: str | dict, value: Any = missing) -> bool:
        if not plugin_name or not isinstance(key, (str, dict)) or not key:
            return False
        if isinstance(key, dict) != (value is missing):
            return False
        updates = dict(key) if isinstance(key, dict) else {key: value}
        if not all(isinstance(k, str) and k for k in updates):
            return False
        try:
            from ..dependencies import plugin_config_store

            store = plugin_config_store.PluginConfigStore()
            unknown = updates.keys() - store.effective_values(plugin_name).keys()
            if unknown and not unknown.issubset(_self_managed_keys(plugin_name)):
                logger.warning(f"[Capability] plugin.config.write 拒绝未声明字段 {plugin_name}.{unknown}")
                return False
            if not store.set_values(plugin_name, updates):
                return False
            from ..infra.ui_event_bus import UIEventBus

            keys = tuple(updates)
            for field in keys:
                UIEventBus.get_instance().publish("plugin.config.changed", plugin_name=plugin_name, key=field, keys=keys)
            return True
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[Capability] plugin.config.write 失败（{plugin_name}）: {e}")
            return False

    return write


def _plugin_config_reset(host: Any, ctx: Any):
    plugin = _plugin_name_of(ctx)

    def reset() -> bool:
        from ..dependencies import plugin_config_store
        from ..infra.ui_event_bus import UIEventBus

        if not plugin or not plugin_config_store.PluginConfigStore().reset(plugin):
            return False
        UIEventBus.get_instance().publish("plugin.config.changed", plugin_name=plugin, key="")
        return True

    return reset


def _secret_account(plugin_name: str, key: str) -> str:
    """系统密钥库 account：强制 plugin:<name>: 前缀，插件间不可互读。"""
    k = str(key or "").strip()
    if not plugin_name or not k:
        return ""
    return f"plugin:{plugin_name}:{k}"


def _secret_read(host: Any, ctx: Any):
    """读本插件自己的凭据（系统密钥库）。

    可选 ``fallback_config_key``：密钥库未命中时回退读旧的插件配置项（明文
    时代的存量数据）。命中且密钥库可用时做一次懒迁移——写进密钥库并把配置
    里的明文清空。密钥库不可用（如无 keyring 的 Linux）时只回退不迁移，
    否则用户已配置的 key 会凭空消失。
    """
    plugin_name = _plugin_name_of(ctx)

    def read(key: str, default: str = "", fallback_config_key: str = "") -> str:
        account = _secret_account(plugin_name, key)
        if not account:
            return default
        try:
            from ..utils.secret_store import SecretStore

            store = SecretStore()
            value = store.get(account)
            if value:
                return value
            if not fallback_config_key:
                return default
            legacy = str(_plugin_config_read(host, ctx)(fallback_config_key, "") or "")
            if not legacy:
                return default
            if store.available and store.set(account, legacy):
                try:
                    from ..dependencies import plugin_config_store

                    plugin_config_store.PluginConfigStore().set_values(plugin_name, {fallback_config_key: ""})
                    logger.info(f"[Capability] secret.read 已将 {plugin_name}.{fallback_config_key} 迁移进密钥库")
                except Exception:  # noqa: BLE001 - 迁移失败不影响本次读取
                    pass
            return legacy
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[Capability] secret.read 失败（{plugin_name}）: {e}")
            return default

    return read


def _secret_write(host: Any, ctx: Any):
    """写本插件自己的凭据；value 为空串 = 删除。密钥库不可用时不落明文。"""
    plugin_name = _plugin_name_of(ctx)

    def write(key: str, value: str = "") -> bool:
        account = _secret_account(plugin_name, key)
        if not account:
            return False
        try:
            from ..utils.secret_store import SecretStore

            store = SecretStore()
            if not str(value or ""):
                store.delete(account)
                return True
            return bool(store.set(account, str(value)))
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[Capability] secret.write 失败（{plugin_name}）: {e}")
            return False

    return write


_NET_HTTP_MAX_BYTES = 10 * 1024 * 1024


def _local_speech(host: Any, ctx: Any):
    from .local_speech import local_speech

    return local_speech


def _net_http(host: Any, ctx: Any):
    """通用 HTTP(S) 请求（数据外发）。

    宿主统一超时 / 重定向 / 证书链 / 响应上限：插件自建 httpx 各写一套，
    代理与系统证书信任只有这一层修得动。
    """

    def request(
        url: str,
        method: str = "GET",
        headers: Any = None,
        params: Any = None,
        json_body: Any = None,
        data: Any = None,
        timeout: float = 30.0,
        max_bytes: int = _NET_HTTP_MAX_BYTES,
        *,
        binary: bool = False,
    ) -> dict:
        target = str(url or "").strip()
        if not target.lower().startswith(("http://", "https://")):
            return {"ok": False, "error": "仅支持 http/https"}
        try:
            import httpx

            from ..utils.tls_trust import system_ssl_context

            limit = max(1024, min(int(max_bytes or _NET_HTTP_MAX_BYTES), _NET_HTTP_MAX_BYTES))
            ssl_ctx = system_ssl_context()
            with httpx.Client(
                timeout=float(timeout or 30.0),
                follow_redirects=True,
                verify=ssl_ctx if ssl_ctx is not None else True,
            ) as client:
                with client.stream(
                    str(method or "GET").upper(),
                    target,
                    headers=headers or None,
                    params=params or None,
                    json=json_body,
                    data=data,
                ) as resp:
                    buf = bytearray()
                    for chunk in resp.iter_bytes():
                        buf.extend(chunk)
                        if len(buf) >= limit:
                            break
                    body = bytes(buf[:limit])
                    return {
                        "ok": True,
                        "status": resp.status_code,
                        "headers": dict(resp.headers),
                        "truncated": len(buf) >= limit,
                        **({"body": body} if binary else {"text": body.decode(resp.encoding or "utf-8", errors="replace")}),
                    }
        except Exception as e:  # noqa: BLE001 - 网络失败由调用方降级
            logger.warning(f"[Capability] net.http 请求失败 {target}: {e}")
            return {"ok": False, "error": str(e)}

    return request


def _task_background(host: Any, ctx: Any):
    """保留旧入口与回调签名。宿主统管排队、试载和卸载。"""
    from .execution import runner

    return runner(ctx, lambda fn: post_to_main(fn))


def _task_compute(host: Any, ctx: Any):
    """在共享进程中使用独立解释器执行无闭包的计算函数。"""
    from .execution import runner

    return runner(ctx, lambda fn: post_to_main(fn), compute=True)


def register(registry) -> None:
    registry.register("storage.data_dir", _storage_data_dir, surface="ui", owner="foundation")
    registry.register("secret.read", _secret_read, surface="ui", owner="foundation")
    registry.register("secret.write", _secret_write, surface="ui", owner="foundation")
    registry.register("net.http", _net_http, surface="ui", owner="foundation")
    registry.register("speech.local", _local_speech, surface="ui", owner="foundation")
    registry.register("task.background", _task_background, surface="ui", owner="foundation")
    registry.register("task.compute", _task_compute, surface="ui", owner="foundation")
    registry.register("plugin.config.read", _plugin_config_read, surface="ui", owner="foundation")
    registry.register("plugin.config.reset", _plugin_config_reset, surface="ui", owner="foundation")
    registry.register("plugin.tools.manage", plugin_host.manage_tools, surface="ui", owner="foundation")
    registry.register("plugin.config.write", _plugin_config_write, surface="ui", owner="foundation")
    registry.register("ui.events", _ui_events, surface="ui", owner="foundation")
    registry.register("plugin.read", _plugin_read, surface="ui", owner="foundation")
    registry.register("plugin.control", _plugin_control, surface="ui", owner="foundation")
    registry.register("plugin.reload_components", plugin_host.reload_components, surface="ui", owner="foundation")
    registry.register("plugin.enable", plugin_host.enable_disable, surface="ui", owner="foundation")
    registry.register("plugin.deps", _plugin_deps, surface="ui", owner="foundation")
    registry.register("state.kv", _state_kv, surface="ui", owner="foundation")
    registry.register("plugin.log", _plugin_log, surface="ui", owner="foundation")
    registry.register("cache.purge", _cache_purge, surface="ui", owner="foundation")
    registry.register("config.read", _config_read, surface="ui", owner="foundation")
    registry.register("config.write", _config_write, surface="ui", owner="foundation")
