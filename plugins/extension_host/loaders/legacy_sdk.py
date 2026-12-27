"""已安装扩展使用的旧版 SDK 导入协议。只在该扩展自己的 Python 命名空间内生效。"""

from __future__ import annotations

import builtins
import importlib.util
import sys
from importlib.machinery import PathFinder, SourceFileLoader
from pathlib import Path
from types import MappingProxyType, ModuleType, SimpleNamespace

from drifox_zero import sdk
from drifox_zero.distribution import root
from drifox_zero.kernel import KNOWN_COMPONENTS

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
    aliases = aliases or {}

    class View:
        def __getattr__(self, key):
            name = aliases.get(key, key)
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
            deps.ui_entries.UIPluginRegistry.get_instance,
            "toggle_floating_card",
            "get_floating_card_widget",
            "_resolve_active_window_provider",
            "_context_providers",
            "_window_main_widgets",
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


def _local_importlib(directory):
    """兼容插件用 spec_from_file_location 加载自己目录中的独立文件。"""

    def spec_from_file_location(name, location=None, **options):
        spec = importlib.util.spec_from_file_location(name, location, **options)
        if spec and spec.origin and type(spec.loader) is SourceFileLoader:
            if Path(spec.origin).resolve().is_relative_to(directory):
                spec.loader = _HelperLoader(name, spec.origin, directory)
        return spec

    util = ModuleType("importlib.util")
    vars(util).update(vars(importlib.util), spec_from_file_location=spec_from_file_location)
    lib = ModuleType("importlib")
    vars(lib).update(vars(importlib), util=util)
    return lib


def _importer(directory, original):
    owner = directory.name
    local_lib = None

    def load(name, globals=None, locals=None, fromlist=(), level=0):
        if not level and isinstance(name, str) and name.startswith("app."):
            path = name[4:]
            module = ModuleType(name)
            module.__getattr__ = lambda key: _member(owner, path, key)
            if path == "plugins.sdk":
                module.__all__ = sdk.__all__
            if not fromlist:
                if path == "plugins.sdk":
                    return SimpleNamespace(plugins=SimpleNamespace(sdk=module))
                raise ModuleNotFoundError(name, name=name)
            return module
        imported = original(name, globals, locals, fromlist, level)
        if not level and name in ("importlib", "importlib.util"):
            nonlocal local_lib
            if local_lib is None:
                local_lib = _local_importlib(directory)
            return local_lib.util if name == "importlib.util" and fromlist else local_lib
        return imported

    return load


def _bind(module, directory):
    namespace = module.__dict__
    original = namespace.get("__builtins__", vars(builtins))
    if isinstance(original, ModuleType):
        original = vars(original)
    namespace["__builtins__"] = {**original, "__import__": _importer(directory, original["__import__"])}


class _HelperLoader(SourceFileLoader):
    def __init__(self, name, path, directory):
        super().__init__(name, path)
        self.directory = directory

    def exec_module(self, module):
        source = Path(self.path).resolve(strict=True)
        if not source.is_relative_to(self.directory):
            raise ImportError("辅助模块已移出所属插件")
        _bind(module, self.directory)
        super().exec_module(module)


class _Helpers:
    """部分旧扩展通过 sys.path 加载同目录下的独立辅助包，按真实来源匹配。"""

    def __init__(self):
        self.packages = {}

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

    def add(self, directory):
        for folder in directory.iterdir():
            if folder.name in KNOWN_COMPONENTS or folder.name in {"deps", "tests"} or folder.is_symlink():
                continue
            if folder.name.isidentifier() and not folder.name.startswith("_") and (folder / "__init__.py").is_file():
                self.packages[folder.name] = self.packages.get(folder.name, frozenset()) | {directory}
        if self.packages and self not in sys.meta_path and PathFinder in sys.meta_path:
            sys.meta_path.insert(sys.meta_path.index(PathFinder), self)

    def release(self, owner):
        for name, directories in tuple(self.packages.items()):
            remaining = frozenset(d for d in directories if d.name != owner)
            if remaining:
                self.packages[name] = remaining
            else:
                self.packages.pop(name, None)
        if not self.packages:
            self.close()

    def close(self):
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
    if not source or not Path(source).resolve().is_relative_to(directory):
        return
    _bind(module, directory)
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
