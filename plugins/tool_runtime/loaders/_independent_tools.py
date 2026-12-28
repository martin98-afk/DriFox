"""独立工具只沿用未改动的已发布入口。索引不拥有模块、工具实例或任何能力。"""

from types import ModuleType
from weakref import ref


class EntryIndex:
    def __init__(self, revision, scope):
        self.revision = revision
        self.scope = ref(scope)
        self.entries = {}

    @classmethod
    def begin(cls, plugin, entries, scope):
        if not getattr(plugin, "_manifest_revision", None):
            return None
        manifest = plugin.manifest
        if (
            manifest.get("tool_reload") != "independent"
            or manifest.get("capabilities") != []
            or any(manifest.get(k) for k in ("module_prefixes", "reload_paths", "dependencies", "config_schema"))
            or any(k in manifest for k in ("service_process", "ui_process", "ui_worker"))
            or not 1 < len(entries) <= 64
            or any(path.parent != plugin.path / "tools" for _, path in entries)
        ):
            return None
        return cls(plugin._manifest_revision, scope)

    def reusable(self, trial, modules, before, owned, enabled):
        # 调用方在成功发布后才替换索引。重扫、换根、工具单项停用或其它注册表写入均需完整注册。
        scope = self.scope()
        if (
            scope is None or scope.closed or scope.effects or scope.publications or scope.snapshot()["resources"]
            or self.revision != trial.selected._manifest_revision
            or self.entries.keys() != {path for _, path in trial.entries}
        ):
            return {}
        found = set()
        result = {}
        for path, (digest, key, module_ref, records) in self.entries.items():
            module = module_ref()
            if module is None or modules.get(key) is not module or module.__name__ != key:
                return {}
            for name, registration in records.items():
                if name not in owned or registration() is not before[name] or not enabled(trial.name, name):
                    return {}
                found.add(name)
            result[path] = digest, module, records
        return result if found == owned else {}

    def record(self, path, digest, module, names, staged):
        self.entries[path] = digest, module.__name__, ref(module), {name: ref(staged.get(name)) for name in names}

    def complete(self, trial, filters, overrides):
        scope = self.scope()
        if (
            filters or overrides or len(self.entries) != len(trial.entries)
            or scope is None or scope.effects or scope.publications or scope.snapshot()["resources"]
        ):
            return False
        return all(type(module()) is ModuleType for _, _, module, _ in self.entries.values())
