"""已安装扩展使用的旧版 SDK 导入协议。只在该扩展自己的 Python 命名空间内生效。"""

from __future__ import annotations

import builtins
import importlib.util
import os
import sys
from importlib.machinery import PathFinder, SourceFileLoader
from pathlib import Path
from threading import RLock
from types import MappingProxyType, ModuleType, SimpleNamespace
from weakref import ref

from drifox_zero import sdk
from drifox_zero.distribution import root
from drifox_zero.kernel import KNOWN_COMPONENTS
from drifox_zero.loaders._source_file import read_source

from .. import dependencies as deps

# 不重建原来的包，也不接受任意模块路径。这里只映射已发布的接口和旧版公开契约。
_CONTRACTS = {
    "plugins.capabilities.resolve": {"caps_for", "pool_for"},
    "plugins.contracts.gateway_platform": {"GatewayPlatformDef"},
    "plugins.contracts.hook_policy": {
        "HookDecision",
        "HookEvent",
        "SessionStartEvent",
        "BuildSystemPromptEvent",
        "PreUserMessageEvent",
        "PostUserMessageEvent",
        "PreAssistantMessageEvent",
        "PostAssistantMessageEvent",
        "PreToolUseEvent",
        "PostToolUseEvent",
        "StopEvent",
        "TeamMailEvent",
        "PluginChangedEvent",
    },
    "plugins.registries.provider_registry": {"ProviderDef"},
    "tools.result": {"ToolResult"},
    "core.builtin_commands": {"FunctionCommandHandlers"},
}


def _store(owner):
    """兼容仅操作自己配置的旧面板。配置始终由当前的存储服务读写。"""
    from ..managers.plugin_config_store import PluginConfigStore

    class Store:
        def __getattr__(self, action):
            if action not in {"get", "get_all", "set_values", "reset"}:
                raise AttributeError(action)

            def call(plugin_name, *args, **kwargs):
                if plugin_name != owner:
                    raise PermissionError(f"{owner} 无法修改或读取其他插件的配置")
                return getattr(PluginConfigStore(), action)(owner, *args, **kwargs)

            return call

    return Store


def _select(get_instance, *members, owner=None, aliases=None):
    """旧调用只取得实际使用的操作，不再交出完整的可写宿主单例。"""
    renames = aliases or {}

    class View:
        def __getattr__(self, key):
            name = renames.get(key, key)
            if name not in members:
                raise AttributeError(key)
            value = getattr(get_instance(), name)
            if isinstance(value, dict):
                return MappingProxyType(value)
            if owner is None or name == "is_initialized":
                return value

            def own_call(plugin_name, *args, **kwargs):
                if plugin_name != owner:
                    raise PermissionError(f"{owner} 只能管理自己的组件")
                return value(owner, *args, **kwargs)

            return own_call

    return SimpleNamespace(get_instance=View)


def _member(owner, path, key):
    if (path == "plugins.sdk" and key in sdk.__all__) or key in _CONTRACTS.get(path, ()):
        return getattr(sdk, key)
    if path == "core.infra.logging_setup" and key == "LOG_ROUTES":
        return deps.log_routes()
    if path == "core.agent" and key == "AgentManager":
        return _select(deps.agents, "get_agent", "list_agents", "list_primary_agents", "list_subagents")
    if path == "core.agent" and key in {"Agent", "create_agent_manager"}:
        return getattr(deps.agent_policy, key)
    if path == "core.chat_session" and key in {"ChatSession", "SessionManager"}:
        return getattr(deps.chat_session, key)
    if path == "plugins.managers.plugin_config_store" and key == "PluginConfigStore":
        return _store(owner)
    if path == "plugins.managers.plugin_manager" and key == "PluginManager":
        from ..managers.plugin_manager import PluginManager

        return _select(
            PluginManager.get_instance,
            "is_initialized",
            "is_enabled",
            "is_component_enabled",
            "disabled_items",
            "set_component_enabled",
            "set_item_enabled",
            "is_item_enabled",
            owner=owner,
        )
    if path == "core.services.plugin_host_service" and key == "PluginHostService":
        from ..host import PluginHostService

        return _select(PluginHostService.get_instance, "on_plugin_component_toggled", owner=owner)
    if path == "tray_manager" and key == "TrayManager":
        return _select(deps.tray, "notify")
    if path == "utils.config" and key == "Settings":
        return _select(deps.base_settings, "llm_primary_agent")
    if path == "tools.registry" and key == "ToolRegistry":
        return _select(deps.tools_registry, "get")
    if path == "plugins.registries.ui_plugin_registry" and key == "UIPluginRegistry":
        return _select(
            deps.ui_entries.view_controls,
            "toggle_floating_card",
            "get_floating_card_widget",
            aliases={"get_card_widget": "get_floating_card_widget"},
        )
    if path == "plugins.registries.provider_registry" and key == "ProviderRegistry":
        return _select(deps.provider_registry.ProviderRegistry.get_instance, "get")
    if path == "plugins.registries.gateway_platform_registry" and key == "GatewayPlatformRegistry":
        return _select(
            deps.gateway_platform_registry.GatewayPlatformRegistry.get_instance,
            "list_platforms",
            "get_platform_ids_by_source",
            "get",
        )
    aliases = {
        ("plugins.capabilities.providers.ui_bridge", "_dispatch"): (deps.ui_dispatch, "dispatch"),
        ("plugins.capabilities.providers.ui_bridge", "preheat_main_thread_dispatcher"): (deps.ui_dispatch, key),
        ("widgets.cards.settings.plugin_config_form", "PluginConfigForm"): (deps.config_form, key),
    }
    binding = aliases.get((path, key))
    if binding:
        return getattr(*binding)
    raise AttributeError(key)


def _local_importlib(directory, consumer):
    """兼容插件用 spec_from_file_location 加载自己目录中的独立文件。"""

    def spec_from_file_location(name, location=None, **options):
        spec = importlib.util.spec_from_file_location(name, location, **options)
        if spec and spec.origin and type(spec.loader) is SourceFileLoader:
            source = Path(spec.origin).resolve()
            if source.is_relative_to(directory):
                _helpers.observe(directory, source.relative_to(directory).parts[0], consumer)
                spec.loader = _HelperLoader(name, spec.origin, directory)
        return spec

    def import_module(name, package=None):
        if isinstance(name, str) and not name.startswith("."):
            _helpers.observe_import(directory, name, consumer)
        return importlib.import_module(name, package)

    util = ModuleType("importlib.util")
    vars(util).update(vars(importlib.util), spec_from_file_location=spec_from_file_location)
    lib = ModuleType("importlib")
    vars(lib).update(vars(importlib), util=util, import_module=import_module)
    return lib


def _importer(directory, original, consumer):
    owner = directory.name
    local_lib = None

    def load(name, globals=None, locals=None, fromlist=(), level=0):
        if not level and isinstance(name, str) and name.startswith("app."):
            path = name[4:]
            module = ModuleType(name)
            module.__dict__["__getattr__"] = lambda key: _member(owner, path, key)
            if path == "plugins.sdk":
                module.__dict__["__all__"] = sdk.__all__
            if not fromlist:
                if path == "plugins.sdk":
                    return SimpleNamespace(plugins=SimpleNamespace(sdk=module))
                raise ModuleNotFoundError(name, name=name)
            return module
        if not level and isinstance(name, str) and _helpers.packages:
            _helpers.observe_import(directory, name, consumer)
        imported = original(name, globals, locals, fromlist, level)
        if not level and name in ("importlib", "importlib.util"):
            nonlocal local_lib
            if local_lib is None:
                local_lib = _local_importlib(directory, consumer)
            return local_lib.util if name == "importlib.util" and fromlist else local_lib
        return imported

    return load


def _bind(module, directory, source):
    namespace = module.__dict__
    original = namespace.get("__builtins__", vars(builtins))
    if isinstance(original, ModuleType):
        original = vars(original)
    consumer = source.relative_to(directory).parts[0].lower()
    namespace["__builtins__"] = {**original, "__import__": _importer(directory, original["__import__"], consumer)}


class _HelperLoader(SourceFileLoader):
    def __init__(self, name, path, directory):
        super().__init__(name, path)
        self.directory = directory

    def exec_module(self, module):
        source = Path(self.path).resolve(strict=True)
        if not source.is_relative_to(self.directory):
            raise ImportError("辅助模块已移出所属插件")
        from .tool_preflight import take_child_code

        # 随包插件声明的模块前缀只复用源码读取，不注入旧版 SDK。
        if self.directory in _tracked:
            _bind(module, self.directory, source)
        # 辅助包与入口一样直接编译当前源码，避免同秒、同长度保存命中旧 pyc。
        data = read_source(source, confined=True)
        _helpers.remember(self.directory, source.relative_to(self.directory).parts[0], self.name, module)
        code = take_child_code(source, data) or self.source_to_code(data, self.path)
        exec(code, vars(module))


class _Helpers:
    """部分旧扩展通过 sys.path 加载同目录下的独立辅助包，按真实来源匹配。"""

    def __init__(self):
        self.packages = {}
        self.lock = RLock()
        self.consumers = {}
        self.members = {}
        self.dirty = {}
        self.candidates = {}
        self.explicit = {}

    def observe_import(self, directory, name, consumer):
        package = name.partition(".")[0]
        owners = self.packages.get(package)
        if not owners or not (source := owners.get(directory)):
            return
        loaded = sys.modules.get(package)
        with self.lock:
            if loaded is not None:
                # 宿主或其它插件已占用同名顶层模块时，不能把它认领为本地依赖。
                reference = self.members.get(directory, {}).get(source.lower(), {}).get(package)
                if reference is None or reference() is not loaded:
                    return
            # 首次导入语法错误时也保留路由，修好辅助包即可重试入口。
            self.observe(directory, source, consumer)

    def observe(self, directory, source, consumer):
        source = source.lower()
        if source in KNOWN_COMPONENTS or source == consumer or source in {"deps", "tests"}:
            return
        with self.lock:
            if directory in _tracked:
                self.consumers.setdefault(directory, {}).setdefault(source, set()).add(consumer)

    def remember(self, directory, source, name, module):
        if source.lower() not in KNOWN_COMPONENTS and sys.modules.get(name) is module:
            with self.lock:
                if directory in _tracked:
                    self.members.setdefault(directory, {}).setdefault(source.lower(), {})[name] = ref(module)

    def routes(self, directory):
        """跟随辅助包之间的导入。只把名称快照交给文件监听器，不持有入口或插件对象。"""
        with self.lock:
            edges = self.consumers.get(directory, {})
            if len(edges) < 2:
                # 没有其它辅助包，只有直接依赖。
                return {source: consumers & KNOWN_COMPONENTS for source, consumers in edges.items()}
            # 从实际消费组件逆向访问各自的依赖。长链和环中的每条边每个组件只访问一次。
            imports = {}
            routes = {source: set() for source in edges}
            for source, consumers in edges.items():
                for consumer in consumers:
                    imports.setdefault(consumer, []).append(source)
            for component in KNOWN_COMPONENTS.intersection(imports):
                for source in self._dependents(imports, (component,)):
                    if source in routes:
                        routes[source].add(component)
            return routes

    @staticmethod
    def _dependents(edges, sources):
        seen, todo = set(), list(sources)
        while todo:
            current = todo.pop()
            if current not in seen:
                seen.add(current)
                todo.extend(edges.get(current, ()))
        return seen

    def mark_all(self, directory):
        """主动重载没有文件通知。等到消费组件实际发布时再清除共享模块。"""
        with self.lock:
            for source, parts in self.routes(directory).items():
                if parts:
                    self.dirty.setdefault(directory, {})[source] = parts

    def mark(self, directory, group, components):
        from .tool_preflight import _MAX_FILES, _prepare_child

        with self.lock:
            edges = self.consumers.get(directory)
            if not edges:
                return
            files = {}
            for part in components:
                for kind, filename in group[part]:
                    path = Path(filename)
                    if path.suffix.lower() != ".py" or not path.is_relative_to(directory) or ".." in path.parts:
                        continue
                    source = path.relative_to(directory).parts
                    if source and source[0].lower() in edges:
                        key = source[0].lower()
                        dirty = self.dirty.setdefault(directory, {})
                        dirty[key] = dirty.get(key, set()) | {part}
                        if kind != 3 and len(files) < _MAX_FILES:
                            files[path] = key
            if files:
                pending = self.candidates.setdefault(directory, {})
                for path, key in files.items():
                    if len(pending) < _MAX_FILES:
                        pending[path] = key
        # 磁盘和编译器不持有路由锁。候选被淘汰时仍由实际导入复核。
        for path in files:
            try:
                _prepare_child(path, directory)
            except Exception:
                continue

    def refresh(self, directory, component):
        if directory in _tracked:
            # 入口可能刚引用了运行中新增的文件。只枚举当前插件的根目录，不递归扫描依赖。
            self.add(directory)
        # 只检查本组件收到的保存。一个辅助包有错时，独立组件仍可发布。
        with self.lock:
            dirty = self.dirty.get(directory)
            if not dirty:
                return False
            changes = {key: parts for key, parts in dirty.items() if component in parts}
            if not changes:
                return False
            pending = self.candidates.get(directory, {})
            files = [path for path, key in pending.items() if key in changes]
        from .tool_preflight import check_child_syntax

        for path in files:
            check_child_syntax(path)
        with self.lock:
            for key, parts in changes.items():
                # 检查期间可能有下一次保存，不能把下一批的请求一同消费。
                if dirty.get(key) is parts:
                    dirty.pop(key)
                    for path in files:
                        if pending.get(path) == key:
                            pending.pop(path)
        self.invalidate(directory, changes)
        return True

    def invalidate(self, directory, changed=(), *, release=False):
        """仅在主线程装载前摘除本包及其导入方。旧实例和正在执行的调用保留原来的引用。"""
        removed = []
        with self.lock:
            edges = self.consumers.get(directory, {})
            members = self.members.get(directory, {})
            # 一批文件共用已访问集合，避免为每个变化都重走整条依赖链。
            targets = set(members) if release else self._dependents(edges, changed)
            for source in targets:
                if not release and source in self.explicit.get(directory, ()):
                    # 宿主已按清单清理子模块。自动推导不能扩大范围并清掉持有业务状态的父包。
                    continue
                for name, reference in members.pop(source, {}).items():
                    module = reference()
                    if module is not None and sys.modules.get(name) is module:
                        sys.modules.pop(name, None)
                        removed.append(name)
            if release:
                self.candidates.pop(directory, None)
                self.dirty.pop(directory, None)
                self.members.pop(directory, None)
                self.consumers.pop(directory, None)
        if removed:
            importlib.invalidate_caches()
        return removed

    def find_spec(self, fullname, path=None, target=None):
        names = self.packages.get(fullname.partition(".")[0])
        if not names:
            return None
        spec = PathFinder.find_spec(fullname, path, target)
        if spec is None or type(spec.loader) is not SourceFileLoader or not spec.origin:
            return None
        source = Path(spec.origin).resolve()
        for directory in names:
            if source.is_relative_to(directory):
                spec.loader = _HelperLoader(fullname, spec.origin, directory)
                return spec
        return None

    def set_prefixes(self, directory, prefixes):
        """清单声明的子模块也从原文装载，避免清除 sys.modules 后仍命中旧字节码。"""
        names = {p.partition(".")[0] for p in prefixes if isinstance(p, str) and p.partition(".")[0].isidentifier()}
        with self.lock:
            if names:
                self.explicit[directory] = {name.lower() for name in names}
            else:
                self.explicit.pop(directory, None)
        if names:
            self._register(directory, {name: name for name in names})

    def add(self, directory):
        local = {}
        with os.scandir(directory) as entries:
            for entry in entries:
                name = entry.name.removesuffix(".py")
                if (
                    not name.isidentifier()
                    or name.startswith("__")
                    or name in KNOWN_COMPONENTS
                    or name in {"deps", "tests"}
                    or entry.is_symlink()
                    or entry.is_junction()
                ):
                    continue
                if name != entry.name and entry.is_file(follow_symlinks=False):
                    local.setdefault(name, entry.name)
                elif entry.is_dir(follow_symlinks=False) and (directory / entry.name / "__init__.py").is_file():
                    local[name] = entry.name
        self._register(directory, local)

    def _register(self, directory, local):
        for name, source in local.items():
            owners = self.packages.get(name, {})
            if owners.get(directory) != source:
                self.packages[name] = {**owners, directory: source}
        if self.packages and self not in sys.meta_path and PathFinder in sys.meta_path:
            sys.meta_path.insert(sys.meta_path.index(PathFinder), self)

    def release(self, owner):
        with self.lock:
            for directory in tuple(self.explicit):
                if directory.name == owner:
                    self.explicit.pop(directory)
            for directory in set(self.members) | set(self.consumers):
                if directory.name == owner:
                    self.invalidate(directory, release=True)
        for name, directories in tuple(self.packages.items()):
            remaining = {d: source for d, source in directories.items() if d.name != owner}
            if remaining:
                self.packages[name] = remaining
            else:
                self.packages.pop(name, None)
        if not self.packages and self in sys.meta_path:
            sys.meta_path.remove(self)

    def close(self):
        with self.lock:
            self.explicit.clear()
            for directory in set(self.members) | set(self.consumers):
                self.invalidate(directory, release=True)
        if self in sys.meta_path:
            sys.meta_path.remove(self)
        self.packages.clear()


_helpers = _Helpers()


def bind_imports(module, directory):
    """仅挂到用户安装目录内的扩展。分发源码和其他 Python 模块均按正常规则导入。"""
    directory = Path(directory)
    if directory.parent == root() / "plugins":
        return
    directory = directory.resolve()
    if directory.parent != (Path(deps.base_paths.get_app_data_dir()) / "plugins").resolve():
        return
    source = getattr(module, "__file__", None)
    if not source or not (source := Path(source).resolve()).is_relative_to(directory):
        return
    _bind(module, directory, source)
    if directory not in _tracked:
        _helpers.add(directory)
        _tracked.add(directory)


_tracked = set()


def release(owner):
    _helpers.release(owner)
    _tracked.difference_update(tuple(path for path in _tracked if path.name == owner))


def close():
    _helpers.close()
    _tracked.clear()
