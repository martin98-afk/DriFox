"""独立工具只沿用未改动的已发布入口。索引不拥有模块、工具实例或任何能力。"""

import hashlib
from types import ModuleType
from weakref import ref

from drifox_zero.capabilities.scope import PluginScope


def helper_versions(folder):
    """私有辅助文件不独立发布。即使通知只包括入口，辅助文件变化也会使整组失效。"""
    from drifox_zero.loaders._source_file import read_source

    result = {}
    remaining = 2 * 1024 * 1024
    for path in folder.iterdir():
        if not path.name.startswith("_") or path.suffix != ".py":
            continue
        if len(result) >= 64:
            return None
        raw = read_source(path, remaining + 1)
        remaining -= len(raw)
        if remaining < 0:
            return None
        result[path] = hashlib.sha256(raw).digest()
    return result


class _ToolScope(PluginScope):
    """首次取池后才进入运行时诊断。只报告入口名，不传递路径或实现。"""

    def __init__(self, plugin, entry):
        super().__init__(plugin, "tool")
        self.entry = entry

    def snapshot(self):
        return {**super().snapshot(), "tool_entry": self.entry}


class EntryBinding:
    """同文件的工具共享授权上限和生存期。池按实际执行宿主生成，不能缓存会话对象。"""

    def __init__(self, plugin, path, limit, module, source, owner, startup):
        self.limit = frozenset(limit)
        self.scope = _ToolScope(plugin.name, path.stem)
        self.module = ref(module)
        self.owner = ref(owner)
        self.path = path
        self.revision = getattr(plugin, "_manifest_revision", None)
        self.digest = hashlib.sha256(source.encode()).digest() if startup else None
        self.helpers = helper_versions(path.parent) if self.revision and startup else None
        self.registered = None

    @classmethod
    def create(cls, plugin, path, module, source, owner, startup):
        if not getattr(plugin, "_manifest_revision", None):
            # 命令行可在全局发现之前加载工具。此时仍按磁盘声明裁剪，不能退回整插件授权。
            from types import SimpleNamespace
            from drifox_zero.contracts.manifest_schema import _manifest_data

            folder = path.parent.parent if path.parent.name == "tools" else path.parent
            manifest = _manifest_data(folder, strict=True)
            plugin = SimpleNamespace(name=manifest.get("name", owner.plugin), path=folder)
        else:
            manifest = getattr(plugin, "manifest", None) or {}
        if "tool_entry_capabilities" not in manifest:
            if any("tool_entry_capabilities" in warning for warning in getattr(plugin, "manifest_warnings", ())):
                raise PermissionError("工具入口能力表格式错误")
            return None
        rules = manifest["tool_entry_capabilities"]
        limit = rules.get(path.stem) if isinstance(rules, dict) else None
        if not isinstance(limit, list) or not all(isinstance(cid, str) and cid for cid in limit):
            raise PermissionError(f"入口没有有效的能力列表: {path.name}")
        if plugin.name != owner.plugin or path.parent != plugin.path / "tools":
            raise PermissionError("入口与插件来源不一致")
        return cls(plugin, path, limit, module, source, owner, startup)


class EntryIndex:
    def __init__(self, revision, scope, helpers):
        self.helpers = helpers
        self.revision = revision
        self.scope = ref(scope)
        self.entries = {}

    @classmethod
    def begin(cls, plugin, entries, scope):
        if not getattr(plugin, "_manifest_revision", None):
            return None
        manifest = plugin.manifest
        mapped = "tool_entry_capabilities" in manifest
        if (
            manifest.get("tool_reload") != "independent"
            or (not mapped and manifest.get("capabilities") != [])
            or (mapped and not isinstance(manifest.get("capabilities"), list))
            or (not mapped and manifest.get("config_schema"))
            or any(
                manifest.get(k)
                for k in (
                    "module_prefixes",
                    "reload_paths",
                    "dependencies",
                    "config_keys",
                    "system_services",
                    "inject",
                )
            )
            or any(k in manifest for k in ("service_process", "ui_process", "ui_worker"))
            or not 1 < len(entries) <= 64
            or any(path.parent != plugin.path / "tools" for _, path in entries)
        ):
            return None
        helpers = helper_versions(plugin.path / "tools")
        return cls(plugin._manifest_revision, scope, helpers) if helpers is not None else None

    def startup_index(self, before, owned):
        # 冷启动分片逐个注册。第一次文件保存时只接受来自同一轮、完整登记的入口。
        previous = None
        for name in owned:
            entry = before[name]._entry_binding
            if (
                entry is None
                or entry.digest is None
                or entry.revision != self.revision
                or entry.helpers != self.helpers
                or not entry.registered
            ):
                return None
            scope, module = entry.owner(), entry.module()
            if scope is None or module is None or name not in entry.registered:
                return None
            if previous is None:
                previous = EntryIndex(self.revision, scope, self.helpers)
            if previous.scope() is not scope:
                return None
            if entry.path not in previous.entries:
                if any(n not in owned or before[n]._entry_binding is not entry for n in entry.registered):
                    return None
                records = {n: ref(before[n]) for n in entry.registered}
                previous.entries[entry.path] = entry.digest, module.__name__, entry.module, records
        return previous

    @staticmethod
    def _independent(scope):
        return (
            scope is not None
            and not scope.closed
            and not scope.effects
            and not scope.publications
            and not scope.pending_setups
            and not scope.has_service_grants
            and not scope.snapshot()["resources"]
        )

    def reusable(self, trial, modules, before, owned, enabled):
        # 调用方在成功发布后才替换索引。重扫、换根、工具单项停用或其它注册表写入均需完整注册。
        scope = self.scope()
        if (
            not self._independent(scope)
            or self.revision != trial.selected._manifest_revision
            or self.entries.keys() != {path for _, path in trial.entries}
        ):
            return {}
        found = set()
        result = {}
        for path, (digest, key, module_ref, records) in self.entries.items():
            module = module_ref()
            if module is None or modules.get(key) is not module or vars(module).get("__name__") != key:
                return {}
            for name, registration in records.items():
                binding = getattr(registration(), "_entry_binding", None)
                if binding is not None and binding.scope.closed:
                    return {}
                if name not in owned or registration() is not before[name] or not enabled(trial.name, name):
                    return {}
                found.add(name)
            result[path] = digest, module, records
        return result if found == owned else {}

    def record(self, path, digest, module, names, staged):
        self.entries[path] = digest, module.__name__, ref(module), {name: ref(staged.get(name)) for name in names}

    def complete(self, trial, filters, overrides):
        scope = self.scope()
        if self.helpers != helper_versions(trial.selected.path / "tools"):
            raise RuntimeError("试载期间工具辅助文件已改变")
        if filters or overrides or len(self.entries) != len(trial.entries) or not self._independent(scope):
            return False
        return all(type(module()) is ModuleType for _, _, module, _ in self.entries.values())
