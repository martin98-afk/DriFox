"""服务注册的平台随注入释放。旧 gateways/ 组件仅作为兼容来源。"""

from dataclasses import replace
from threading import RLock

from app.plugins.sdk import GatewayPlatformDef


def _legacy():
    from app.plugins.registries.gateway_platform_registry import GatewayPlatformRegistry

    return GatewayPlatformRegistry.get_instance()


class Platforms:
    def __init__(self):
        self._lock = RLock()
        self._items = {}

    def get(self, pid):
        with self._lock:
            return self._items.get(pid) or _legacy().get(pid)

    def list_platforms(self):
        items = {d.platform_id: d for d in _legacy().list_platforms()}
        with self._lock:
            items.update(self._items)
        return sorted(items.values(), key=lambda d: d.ui_order)

    def get_platform_ids_by_source(self, source):
        return [d.platform_id for d in self.list_platforms() if d.source == source]

    def register(self, plugin_name, definition, service):
        if not plugin_name or not isinstance(definition, GatewayPlatformDef) or not definition.platform_id:
            raise ValueError("缺少平台插件名或平台定义")
        pid = definition.platform_id
        item = replace(definition, source=f"plugin:{plugin_name}")
        with self._lock:
            if self.get(pid):
                raise ValueError(f"平台 {pid} 已注册")
            self._items[pid] = item

        def remove():
            with self._lock:
                if self._items.get(pid) is not item:
                    return
                del self._items[pid]
            manager = service.get_manager()
            if manager:
                manager.remove_adapters([pid], wait=True)

        try:
            manager = service.get_manager()
            if manager:
                manager.activate_platform(pid)
        except Exception:
            remove()
            raise
        return remove


platforms = Platforms()
