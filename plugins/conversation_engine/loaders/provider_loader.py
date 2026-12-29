# -*- coding: utf-8 -*-
"""
服务商插件加载器 — 扫描 plugins/*/providers/*.py 的 register(registry) 入口

约定（与 tools 插件完全对称）：
- 插件目录：`plugins/<name>/providers/<provider>.py`
- 每个文件暴露 `register(registry)` 函数（入参 ProviderRegistry 代理），
  内部调用 registry.register(ProviderDef(...)) 或 registry.define(name=..., ...)
- 服务商定义（icon/url/模型/能力/余额/用量 fetcher）完全由插件内联声明

扫描范围（含系统插件）：
- 工作树 `plugins/`（含 `plugins/system-providers/providers/` 系统内置服务商插件）
- 用户插件目录 `<app_data>/plugins/`

热重载：
- 宿主监听文件变更，定向试载成功后发布服务商
- 幂等：重扫按插件名清理已不存在文件的注册
- 优先级：user 插件可覆盖 system 插件的同名服务商（user > system）
"""

from __future__ import annotations

import importlib.util
import json
import os
import sys
import threading
import weakref
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
from hashlib import sha256
from pathlib import Path
from typing import Dict, List, Optional, Set

from loguru import logger

from drifox_zero.capabilities.scope import PluginScope
from drifox_zero.loaders._entrypoint import call_entry, execute_entry
from drifox_zero.loaders._source_file import read_entry_text, read_source
from ..dependencies import roots as _roots_service
from ..registries.provider_registry import ProviderRegistry

_PLUGIN_ROOTS: List[Path] = _roots_service.load_roots()


def _is_plugin_load_blocked(plugin_name: str) -> bool:
    """P1/P2：检查插件是否被版本/平台门禁拦截（load_blocked）。

    拦截的插件其服务商不进 registry——已注册过的会在后续重扫中被清理。
    """
    return _roots_service.is_plugin_load_blocked(plugin_name, log_tag="[ProviderLoader]")


def _is_plugin_enabled(plugin_name: str) -> bool:
    """按插件启用状态过滤服务商加载（对齐 PluginToolLoader._is_plugin_enabled）。

    统一以 Settings.enabled_plugins 为准。pm 未初始化时（真实启动链中
    drifox_zero 可能在 backend.initialize 之前被导入）直接读 Settings。
    """
    try:
        from ..dependencies import extensions_manager

        pm = extensions_manager()
        if pm.is_initialized():
            if not pm.has_plugin(plugin_name):
                return True
            return pm.is_enabled(plugin_name)
        from ..dependencies import base_settings

        cfg = base_settings()
        saved = cfg.enabled_plugins.value or []
        disabled = cfg.disabled_plugins.value or []
        if not saved and not disabled:
            return True
        return plugin_name in saved
    except Exception as e:
        logger.warning(f"[ProviderLoader] 插件启用状态检查失败，默认加载 {plugin_name}: {e}")
        return True


def _is_component_enabled(plugin_name: str, component: str = "providers") -> bool:
    """按组件级禁用集过滤服务商加载（D9：插件内部 providers 子项开关）

    与 _is_plugin_enabled 同源策略：pm 已初始化时走 pm（带进程内缓存），
    否则直接读 Settings（导入期可用）。读取失败默认加载。
    """
    try:
        from ..dependencies import extensions_manager

        pm = extensions_manager()
        if pm.is_initialized():
            if not pm.has_plugin(plugin_name):
                return True
            return pm.is_component_enabled(plugin_name, component)
        from ..dependencies import base_settings

        disabled = base_settings().disabled_plugin_components.value or []
        return f"{plugin_name}:{component}" not in set(disabled)
    except Exception as e:
        logger.warning(f"[ProviderLoader] 组件启停检查失败，默认加载 {plugin_name}: {e}")
        return True


def _iter_provider_modules(plugin_root: Path, only: str = ""):
    """定向重载只访问选中目录，注册来源使用清单名。"""
    if not plugin_root.is_dir():
        return
    from ..dependencies import extensions_manager

    pm = extensions_manager()
    if only:
        selected = pm.get_plugin(only) if pm.is_initialized() else None
        directory = selected.path if selected else plugin_root / only
        if directory.parent != plugin_root and directory.parent.resolve() != plugin_root.resolve():
            return
        candidates = ((directory, only),)
    else:
        aliases = {p.path: p.name for p in pm.list_plugins() if p.path.name != p.name} if pm.is_initialized() else {}
        candidates = ((d, aliases.get(d, d.name)) for d in _roots_service.ordered_plugin_dirs(plugin_root))
    selected_dir = _roots_service.is_selected_plugin_dir
    for plugin_dir, plugin_name in candidates:
        # 定向重载可能拿到上次发现的 Path，只有本轮 iterdir 返回的目录项可复用。
        is_dir = plugin_dir.is_dir() if only else plugin_dir.info.is_dir()
        if not is_dir or not selected_dir(plugin_dir):
            continue
        providers_dir = plugin_dir / "providers"
        if providers_dir.is_dir():
            for py in sorted(providers_dir.glob("*.py")):
                if not py.name.startswith("_"):
                    yield plugin_name, py


class _ProviderRegistryProxy:
    """服务商注册代理 — 强制注入 source 与同名覆盖规则。

    插件代码的 `register(registry)` 收到的是本代理而非裸 ProviderRegistry：
    - source 强制为 `plugin:<plugin_name>`（热重载清理依赖）
    - 同名覆盖规则（root_kind 优先级）：
        * 同根内：已被其他插件占用时不覆盖（先注册者优先；同插件重扫由 watcher 卸载兜底）
        * 跨根：user 插件（高优先级）可覆盖 system 插件（低优先级）的同名服务商
    """

    def __init__(
        self,
        registry: ProviderRegistry,
        plugin_name: str,
        root: Optional[Path] = None,
        root_tracker: Optional[dict] = None,
    ):
        self._registry = registry
        self._plugin_name = plugin_name
        self._root = root
        self._root_kind = _roots_service.root_kind(root)
        self._root_tracker = root_tracker if root_tracker is not None else {}
        self.registered_names: Set[str] = set()
        self.offered_names: set[str] = set()
        self.rejected = False
        self.directory = root / plugin_name if root else None

    def register(self, provider, source: str = "") -> bool:
        """注册一个服务商定义（ProviderDef 或任意带 source 属性的定义对象）

        返回 True 表示注册成功；False 表示被同名保护拒绝或 ProviderDef 非法。
        """
        from ..registries.provider_registry import ProviderDef

        name = getattr(provider, "name", None)
        if not isinstance(name, str) or not name.strip():
            self.rejected = True
            logger.warning(f"[ProviderLoader] 非法服务商定义（缺少 name）: {provider}")
            return False

        # 插件自带图标目录：<plugin>/providers/icons/（深色）+ providers/icons_light/
        # （浅色，icon 自包含，与 tools 机制对称）
        if isinstance(provider, ProviderDef):
            if self.directory is not None:
                _icons = self.directory / "providers" / "icons"
                if _icons.is_dir():
                    provider.icon_dir = str(_icons)
                _icons_light = self.directory / "providers" / "icons_light"
                if _icons_light.is_dir():
                    provider.icon_dir_light = str(_icons_light)

        # 同名覆盖判定（root_kind 优先级）。被高优先级遮蔽的入口仍需记账，供卸载时恢复。
        self.offered_names.add(name)
        src_root = self._root_tracker.get(name) if self._root is not None else None
        existing = self._registry.peek(name)
        is_cross_root = src_root is not None and src_root != self._root
        if is_cross_root:
            # 跨根：仅允许高等级覆盖低等级
            if existing is not None and not existing.source.startswith("plugin:"):
                self.rejected = True
                return False
            if _roots_service.ROOT_KIND_PRIORITY.get(self._root_kind, 0) <= _roots_service.ROOT_KIND_PRIORITY.get(_roots_service.root_kind(src_root), 0):
                return False
        else:
            # 同根/无 root/首次注册：已被其他插件占用时不覆盖
            if existing is not None and existing.source != f"plugin:{self._plugin_name}":
                self.rejected = True
                return False

        # 来源由加载器确定，忽略插件自报的 source。跨根覆盖只替换当前同名定义。
        ok = self._registry.register(
            provider, source=f"plugin:{self._plugin_name}", replace=existing if is_cross_root else None
        )
        if not ok:
            self.rejected = True
        if ok:
            self.registered_names.add(name)
            if self._root is not None:
                self._root_tracker[name] = self._root
        return ok


@contextmanager
def _entry_session(registry: ProviderRegistry, cleanup: ExitStack):
    """扫描期间的入口只登记依赖。退出扫描锁后，先回收被替换或失败的入口，再启动新依赖。"""
    from drifox_zero.capabilities.registry import CapabilityRegistry

    pending = {}
    try:
        yield pending
    finally:
        retired, published = registry.reconcile_entry_scopes(pending)
        for scope in reversed(published):
            cleanup.callback(CapabilityRegistry.get_instance()._start_published_effects, scope)
        for scope in retired:
            cleanup.callback(scope.close)


def _rollback_provider_modules(journal: dict) -> None:
    """只撤回本次写入且尚未被其他加载替换的模块。"""
    for key, (prior, candidate) in journal.items():
        if sys.modules.get(key) is not candidate:
            continue
        if prior is None:
            del sys.modules[key]
        else:
            sys.modules[key] = prior


def _provider_bytes(path: Path, limit: int = -1) -> bytes:
    if path.parent.is_symlink():
        raise PermissionError("服务商目录不能是符号链接")
    return read_source(path, limit)


def _load_module(
    plugin_name: str,
    path: Path,
    *,
    scope: PluginScope,
    strict: bool = False,
    source: str | None = None,
    journal: dict | None = None,
    selected=None,
):
    """加载服务商插件模块（唯一模块名，避免命名冲突；显式 compile 绕过 pyc 缓存）"""
    mod_name = f"_plugin_provider_{plugin_name}_{path.stem}"
    prior = sys.modules.get(mod_name)
    if mod_name in sys.modules and getattr(prior, "__drifox_provider_owner__", None) != plugin_name:
        raise ImportError(f"服务商模块名已被占用: {mod_name}")
    # P5/P1b：exec 前 AST 聚合门（parse-once）——sys.modules 声明式放行判定
    # + register 入口检查 + 危险 import 审计，共享单次 ast.parse（原为 2 次）。
    # 服务商约定与 tool 一致：必须 register(registry)。
    try:
        if source is None:
            source = read_entry_text(path)
    except (OSError, UnicodeDecodeError) as e:
        if strict:
            raise
        logger.warning(f"[ProviderLoader] 读取 {path} 失败: {e}")
        return None
    from drifox_zero.loaders._ast_guard import guard_plugin_source

    # 声明式放行：与 ui/tool/runtime loader 同口径——插件在 plugin.json 声明的
    # module_prefixes 允许注册自有共享模块；历史缺口：此处漏传 → 摘除（热重载
    # purge 按声明）与放行不对称，重载后共享模块进不了 sys.modules。
    from drifox_zero.contracts.manifest_schema import host_module_prefixes

    # 候选只提供语法事实和代码。当前清单、已有模块归属仍须在执行前重新检查。
    code = None
    if strict:
        from ..dependencies import tool_preflight

        code = tool_preflight.take_code(path, source)
    try:
        prefixes = host_module_prefixes(path.parent.parent, selected)
    except PermissionError as exc:
        if strict:
            raise
        logger.warning("[ProviderLoader] 跳过 {}: {}", path, exc)
        return None
    guard, compile_input = guard_plugin_source(
        source,
        path,
        require_register=True,
        component="ProviderLoader",
        allowed_sys_modules=prefixes,
        plugin_dir=path.parent.parent,
    )
    if guard.syntax_error or guard.rejected_writes or not guard.has_register:
        if strict and (guard.syntax_error or guard.rejected_writes or prior is not None):
            raise ImportError(f"服务商模块校验未通过: {path.name}")
        # 拒载原因已由聚合门输出 warning
        return None
    if guard.dangerous_imports:
        # A4：危险 import 审计（仅日志告警，不拒载）——对齐 tool/runtime loader 审计口径。
        _audit_detail = "; ".join(f"line {ln}: {sym}" for ln, sym in guard.dangerous_imports)
        logger.warning(
            f"[ProviderLoader] [AST审计] 插件 {plugin_name} 服务商模块含模块级危险 import"
            f"（已放行，仅告警）: {_audit_detail} ({path})"
        )
    spec = importlib.util.spec_from_file_location(mod_name, path)
    if spec is None or spec.loader is None:
        if strict:
            raise ImportError(str(path))
        logger.warning(f"[ProviderLoader] 无法加载 {path}")
        return None
    module = importlib.util.module_from_spec(spec)
    module.__dict__["__builtins__"] = __builtins__
    # 在顶层语句执行前绑定真实清单名。目录名不等于清单名时也不能走内置全量授权。
    module.__dict__["__drifox_runtime_scope__"] = scope
    try:
        if code is None:
            code = compile(compile_input, str(path), "exec")
        del compile_input
        if selected is not None:
            from ..dependencies import extensions_manager

            manager = extensions_manager()
            if selected.path != path.parent.parent or not manager.component_is_current(selected, "providers"):
                raise ImportError(f"{plugin_name} 服务商入口的清单已失效")
        if sys.modules.get(mod_name) is not prior or (prior is None and mod_name in sys.modules):
            raise ImportError(f"服务商模块在编译期间被替换: {mod_name}")
        if journal is not None:
            journal[mod_name] = (prior, module)
        sys.modules[mod_name] = module
        from ..dependencies import bind_imports

        bind_imports(module, path.parent.parent)
        execute_entry(code, module)
        if sys.modules.get(mod_name) is not module:
            raise ImportError(f"服务商模块在执行期间被替换: {mod_name}")
    except Exception as e:
        logger.warning(f"[ProviderLoader] 加载 {path} 失败: {e}")
        _rollback_provider_modules({mod_name: (prior, module)})
        if strict:
            raise
        return None
    module.__dict__["__drifox_provider_owner__"] = plugin_name
    return module


def _run_register(
    registry: ProviderRegistry,
    plugin_name: str,
    py_path: Path,
    root: Path,
    root_tracker: dict,
    *,
    pending: dict,
    strict=False,
    source: str | None = None,
    journal: dict | None = None,
    selected=None,
) -> Set[str]:
    """执行单个 providers/*.py 的 register(registry)，返回注册成功的服务商名集合"""
    scope = PluginScope(plugin_name)
    scope.pending_setups = {}
    pending[scope] = {}
    module = _load_module(
        plugin_name, py_path, scope=scope, strict=strict, source=source, journal=journal, selected=selected
    )
    if module is None:
        return set()
    register_fn = getattr(module, "register", None)
    if not callable(register_fn):
        if strict:
            raise ImportError(f"{py_path} 缺少 register(registry) 入口")
        logger.warning(f"[ProviderLoader] {py_path} 缺少 register(registry) 入口")
        return set()

    proxy = _ProviderRegistryProxy(registry, plugin_name, root, root_tracker)
    proxy.directory = py_path.parent.parent
    # 调用方一律传入候选表，失败时直接丢弃。不能按插件名清除其它文件已经发布的定义。
    call_entry(register_fn, proxy)
    if strict and proxy.rejected:
        raise ValueError(f"{py_path} 服务商定义无效")
    if scope.closed or sys.modules.get(f"_plugin_provider_{plugin_name}_{py_path.stem}") is not module:
        raise ImportError(f"服务商模块在注册期间已失效: {py_path}")
    pending[scope] = {name: registry.peek(name) for name in proxy.registered_names}
    module.__dict__["__drifox_provider_names__"] = frozenset(proxy.offered_names)
    names = proxy.registered_names
    if names:
        logger.debug(f"[ProviderLoader] 插件 {plugin_name} 注册服务商: {sorted(names)}")
    return names


def _owned_provider_modules(plugin_name: str) -> dict:
    prefix = f"_plugin_provider_{plugin_name}_"
    # 仅快照名称，避免热更新时拷贝整张模块表并持有无关模块。
    owned = {}
    for name in tuple(sys.modules):
        if name.startswith(prefix):
            module = sys.modules.get(name)
            if getattr(module, "__drifox_provider_owner__", None) == plugin_name:
                owned[name] = module
    return owned


def _purge_provider_modules(plugin_name: str) -> int:
    owned = _owned_provider_modules(plugin_name)
    for name, module in owned.items():
        if sys.modules.get(name) is module:
            sys.modules.pop(name, None)
    return len(owned)


def load_providers(
    registry: Optional[ProviderRegistry] = None,
    plugin_roots: Optional[List[Path]] = None,
    root_tracker: Optional[Dict[str, Path]] = None,
) -> Dict[str, Set[str]]:
    """扫描并注册全部服务商插件（含系统插件）。

    Returns:
        {plugin_name: {provider_name, ...}} — 本次加载的插件服务商映射
    """
    registry = registry or ProviderRegistry.get_instance()
    roots = plugin_roots if plugin_roots is not None else _PLUGIN_ROOTS
    with ExitStack() as cleanup, _entry_session(registry, cleanup) as pending:
        return _load_roots(registry, roots, root_tracker if root_tracker is not None else {}, pending)


def _load_roots(registry, roots, root_tracker, pending) -> Dict[str, Set[str]]:
    loaded: Dict[str, Set[str]] = {}
    for root in roots:
        for plugin_name, py_path in _iter_provider_modules(Path(root)):
            # 对齐插件工具：插件被 Settings 禁用后其服务商不再注册
            if not _is_plugin_enabled(plugin_name):
                logger.info(f"[ProviderLoader] 跳过已禁用插件的服务商: {plugin_name}")
                continue
            # D9：providers 组件整类停用时跳过
            if not _is_component_enabled(plugin_name):
                logger.info(f"[ProviderLoader] 跳过 providers 组件已停用的插件: {plugin_name}")
                continue
            # P1/P2：版本/平台门禁——load_blocked 插件不加载其服务商
            if _is_plugin_load_blocked(plugin_name):
                logger.warning(f"[ProviderLoader] 跳过被门禁拦截插件的服务商: {plugin_name}")
                continue
            journal = {}
            try:
                source = f"plugin:{plugin_name}"
                before = registry.snapshot()
                candidate = registry.stage_reload(source, before, set(before))
                origins = root_tracker.copy()
                new_names = _run_register(
                    candidate, plugin_name, py_path, Path(root), origins, pending=pending, journal=journal
                )
                if new_names:
                    registry.publish_reload(source, before, candidate)
                    root_tracker.update({name: origins[name] for name in new_names})
                elif any(prior is not None for prior, _ in journal.values()):
                    _rollback_provider_modules(journal)
                loaded.setdefault(plugin_name, set()).update(new_names)
            except Exception as e:
                _rollback_provider_modules(journal)
                logger.warning(f"[ProviderLoader] 插件 {plugin_name} register 失败: {e}")
    return loaded


@dataclass
class _ProviderIndex:
    """只索引上一次成功加载的独立入口，保留摘要与名称，不保留源码、模块或宿主。"""

    manifest: str
    digests: dict[Path, bytes]
    entries: dict[Path, set[str]] = field(default_factory=dict)
    identities: dict[str, weakref.ReferenceType] = field(default_factory=dict)
    modules: dict[str, weakref.ReferenceType] = field(default_factory=dict)

    def intact(self) -> bool:
        """只查已登记的入口。文件路径相同不能证明模块还是原实例。"""
        for name, reference in self.modules.items():
            module = reference()
            if module is None or sys.modules.get(name) is not module or module.__drifox_runtime_scope__.closed:
                return False
        return True

    @staticmethod
    def read(plugin_name: str, paths: list[tuple[Path, Path]]) -> tuple[_ProviderIndex | None, dict[Path, bytes]]:
        from ..dependencies import extensions_manager

        plugin = extensions_manager().get_plugin(plugin_name)
        if plugin is None:
            return None, {}
        manifest = plugin.manifest or {}
        if manifest.get("independent_providers") is not True or manifest.get("module_prefixes") or not paths:
            return None, {}
        folder = plugin.path / "providers"
        if any(path.parent != folder for _, path in paths):
            return None, {}
        # 只有直接子文件可以独立更新。辅助文件也参与比较，避免复用依赖已变的入口。
        if folder.is_symlink():
            raise PermissionError("服务商目录不能是符号链接")
        sources = {}
        remaining = 2 * 1024 * 1024
        # 使用枚举时的文件类型。逐字节核对全部摘要，只为实际重载的入口解码。
        with os.scandir(folder) as files:
            for file in files:
                if not os.path.normcase(file.name).endswith(".py"):
                    continue
                if not file.is_file(follow_symlinks=False):
                    return None, {}
                path = Path(file.path)
                raw = read_source(path, remaining + 1)
                remaining -= len(raw)
                if remaining < 0:
                    return None, {}
                sources[path] = raw
        if any(path not in sources for _, path in paths):
            raise RuntimeError("服务商目录在读取期间变化")
        digests = {path: sha256(source).digest() for path, source in sources.items()}
        return _ProviderIndex(json.dumps(manifest, sort_keys=True), digests), sources

    def reusable(self, previous, before, owned) -> dict[Path, set[str]]:
        if not previous or self.manifest != previous.manifest or self.digests.keys() != previous.digests.keys():
            return {}
        if previous.identities.keys() != owned or any(previous.identities[n]() is not before[n] for n in owned):
            return {}
        changed = {path for path, digest in self.digests.items() if previous.digests[path] != digest}
        # 没有源码差异也可能是手动重载或外部资源更新，仍完整执行。
        if not changed or not changed.issubset(previous.entries):
            return {}
        if not previous.intact():
            return {}
        keep = {p: names for p, names in previous.entries.items() if p not in changed}
        if keep:
            self.modules = previous.modules.copy()
        return keep


class ProviderWatcher:
    """宿主负责监听。启动时全量对齐，热重载时只试载目标服务商。"""

    def __init__(self, registry: Optional[ProviderRegistry] = None, roots: Optional[List[Path]] = None):
        self._registry = registry or ProviderRegistry.get_instance()
        self._roots = roots if roots is not None else _PLUGIN_ROOTS
        self._root_tracker: Dict[str, Path] = {}
        self._scan_lock = threading.Lock()
        self._indexes: dict[str, _ProviderIndex] = {}
        # 快路径三条规定所需状态：
        # - _scanned_once：本 watcher 是否至少完整扫过一次（封死「外部直接
        #   load_providers 注册 + watcher 无记忆」失配窗口）
        # - _last_py_files：上次全扫时的磁盘 providers/*.py 三元组集
        self._scanned_once = False
        self._last_py_files: set = set()

    def registered_plugins(self) -> set[str]:
        return _registered_sources(self._registry)

    def _py_files(self) -> set:
        """磁盘 providers/*.py 三元组集：(root_kind, plugin_name, py.name)。

        用文件级而非插件名集合：删单个 .py 不改插件名集合（旧实现因此漏判）；
        也不用 item 级：ProviderDef.name 与文件名无关（opencode.py 一文件可注册
        多个服务商）。root_kind 参与三元组，避免不同根的同名文件互相抵消。
        """
        files: set = set()
        for root in self._roots:
            kind = _roots_service.root_kind(root)
            for pname, py in _iter_provider_modules(Path(root)):
                files.add((kind, pname, py.name))
        return files

    def _align_needed(self) -> bool:
        """快路径判定：是否需要全量重扫。三条规定（#18 修复删文件后服务商残留）。

        历史缺陷：旧实现只对比「磁盘插件名集合 vs registry.provider_sources()」,
        删单个 providers/*.py 不改插件名集合 → 判无差异 → 跳过全扫 → 服务商
        永久残留（存量失败 test_scan_now_removes_provider_deleted_after_warmup）。

        规定：
        1. ``_scanned_once`` 为 False 恒返回 True——启动链 warmup_providers()
           直接注册不经本 watcher，此时 registry 有内容而 watcher 无记忆，
           任何对比都会误判「无差异」。首扫必须放行。
        2. py 文件级对比（见 _py_files），不用插件名集合、不用 item 级。
        3. 文件级无差异后再核对启用态（enabled/component/load_blocked 过滤后的
           磁盘插件名 vs registry 来源名）。

        任何异常保守返回 True 回退全扫。

        ⚠️ 判定内严禁调 ProviderRegistry.names()/all()——它们触发 ensure_loaded
        → warmup_providers → load_providers，在持 _scan_lock 的判定内会拉起
        不持锁的并行加载路径（竞态）。只允许 provider_sources()。
        """
        try:
            # 规定 1：未完整扫过一次 → 恒放行
            if not self._scanned_once:
                return True
            # 规定 2：文件级对比（删/增 .py 均可感知）
            files = self._py_files()
            if files != self._last_py_files:
                return True
            # 规定 3：启用态对比
            disk = {name for _, name, _ in files}
            expect = {
                p for p in disk if _is_plugin_enabled(p) and _is_component_enabled(p) and not _is_plugin_load_blocked(p)
            }
            actual = {s[len("plugin:") :] for s in self._registry.provider_sources()}
            return expect != actual
        except Exception as e:
            logger.debug(f"[ProviderWatcher] 对齐差异判定失败，保守回退全量重扫: {e}")
            return True

    def scan_now(self) -> None:
        """全量重扫：先注销注册表中全部插件来源服务商，再全量重新注册（幂等）。

        ⚡️ 对齐快路径：注册表实际注册集与磁盘期望注册集一致时直接返回
        （零卸载零重注册），见 _align_needed。快路径三条规定含
        ``_scanned_once`` 守卫与 py 文件级对比，删单个 providers/*.py 不再漏判
        （#18 修复 test_scan_now_removes_provider_deleted_after_warmup）。

        卸载以注册表实际内容为准（而非 watcher 自身的加载记忆）：
        启动链 warmup_providers() 直接注册不经 watcher，且重扫时同名保护
        会拒绝重复注册使记忆失真（永远为空），按记忆卸载会漏清已删除
        文件对应的服务商（残留 bug 回归点，见 tests/core/test_provider_watcher.py）。

        全扫末尾记录磁盘 py 快照并置 ``_scanned_once``（快照以磁盘真实状态为准）。
        """
        with ExitStack() as cleanup, self._scan_lock, _entry_session(self._registry, cleanup) as pending:
            if not self._align_needed():
                logger.debug("[ProviderWatcher] 服务商启用状态无差异，跳过全量重扫")
                return
            # 1) 按注册表实际内容注销全部插件来源
            for source in self._registry.provider_sources():
                self._registry.clear_source(source)
            self._root_tracker = {}
            self._indexes.clear()
            # 2) 全量重扫注册
            try:
                _load_roots(self._registry, self._roots, self._root_tracker, pending)
            except Exception as e:
                logger.warning(f"[ProviderWatcher] 全量重扫失败: {e}")
            # 3) 记录磁盘快照并置位：快照必须以**磁盘真实状态**为准而非注册结果
            #    （部分注册失败时注册表 ≠ 磁盘，用注册结果会漏判后续变更）
            self._last_py_files = self._py_files()
            self._scanned_once = True

    def adopt_existing_state(self) -> None:
        """收编启动链 warmup_providers() 已注册的现状，避免首扫全量重建。

        warmup 直接注册不经本 watcher；若不收编，首扫 _scanned_once=False 恒放行，
        注册表全部插件来源被卸载后原样重注册一遍（实测 16 服务商 ×2）。
        收编后首扫走正常对比：py 快照一致 + 启用态一致 → 跳过；warmup 部分失败
        （注册表缺项）由规定 3 启用态对比兜底触发重建，不留残漏。
        """
        with self._scan_lock:
            if not self._registry.provider_sources():
                return
            self._last_py_files = self._py_files()
            # warmup 在本 watcher 之前执行，目录被删后也必须知道此前生效的根。
            origins = {}
            for root in self._roots:
                root_kind = _roots_service.root_kind(root)
                for kind, name, _ in self._last_py_files:
                    if kind == root_kind:
                        origins[f"plugin:{name}"] = root
            self._root_tracker = {
                n: origins[p.source] for n, p in self._registry.snapshot().items() if p.source in origins
            }
            self._scanned_once = True
            logger.debug("[ProviderWatcher] 已收编 warmup 注册现状，首扫走快路径对比")

    def _plugin_provider_names(self, plugin_name: str) -> Set[str]:
        """按注册表实际内容反查某插件注册的服务商名（对齐 scan_now 的"以注册表为准"）"""
        source = f"plugin:{plugin_name}"
        return {n for n, p in self._registry.snapshot().items() if p.source == source}

    def _root_of_plugin(self, plugin_name: str) -> Optional[Path]:
        """反推某插件名所属扫描根（磁盘目录可能已删除）。

        ⚠️ 不能用「set 遍历取首个命中」：`_plugin_provider_names` 返回 set，迭代顺序
        随字符串 hash 种子变化，跨根覆盖下约 96.6% 概率拿到低等级根 → removed_rank
        偏小 → 卸载高等级版本后低等级版本无法恢复（与 tools 侧同构缺陷，#28）。

        方案 M1（与 plugin_tool_loader._root_of_plugin 一致）：优先委托
        PluginManager 权威归属；不可用时回落「取 rank 最高的根」。
        """
        # 1) 权威来源：PluginManager 记录的插件归属（info.path 的父目录即扫描根）
        try:
            from ..dependencies import extensions_manager

            pm = extensions_manager()
            if pm.is_initialized():
                info = pm.get_plugin(plugin_name)
                if info is not None and getattr(info, "plugin_type", "") == _roots_service.ROOT_KIND_USER:
                    return Path(info.path).parent
        except Exception as e:
            logger.debug(f"[ProviderLoader] _root_of_plugin 查询 PluginManager 失败，回落 tracker: {e}")

        # 2) 回落：在 tracker 记录的所有根里取 rank 最高者（不是首个）
        best_root: Optional[Path] = None
        best_rank = -1
        seen: set[Path] = set()
        for name in self._plugin_provider_names(plugin_name):
            r = self._root_tracker.get(name)
            if r is None or r in seen:
                continue
            seen.add(r)
            rank = _roots_service.ROOT_KIND_PRIORITY.get(_roots_service.root_kind(r), 0)
            if rank > best_rank:
                best_rank = rank
                best_root = Path(r)
        return best_root

    def _restore_lower_roots(self, removed_rank: int, names: set[str], pending: dict) -> None:
        """只重新校验和执行被覆盖的入口。旧模块仅提供索引，不能直接恢复过期定义。"""
        if not names or removed_rank <= _roots_service.ROOT_KIND_PRIORITY[_roots_service.ROOT_KIND_SYSTEM]:
            return
        for key, module in sys.modules.copy().items():
            if not key.startswith("_plugin_provider_"):
                continue
            plugin = getattr(module, "__drifox_provider_owner__", None)
            if not plugin or not names.intersection(getattr(module, "__drifox_provider_names__", ())):
                continue
            if not module.__file__:
                continue
            path = Path(module.__file__)
            root = path.parent.parent.parent
            if root not in self._roots or _roots_service.ROOT_KIND_PRIORITY.get(_roots_service.root_kind(root), 0) >= removed_rank:
                continue
            if not _is_plugin_enabled(plugin) or not _is_component_enabled(plugin) or _is_plugin_load_blocked(plugin):
                continue
            if (plugin, path) not in _iter_provider_modules(root, only=plugin):
                continue
            candidate = ProviderRegistry()
            journal = {}
            try:
                _run_register(candidate, plugin, path, root, {}, pending=pending, strict=True, journal=journal)
            except Exception:
                _rollback_provider_modules(journal)
                logger.exception("[ProviderLoader] 恢复被覆盖的服务商失败: {}", path)
                continue
            for name, item in candidate.snapshot().items():
                if name in names and self._registry.register(item, source=f"plugin:{plugin}"):
                    self._root_tracker[name] = root

    def unload_plugin(self, plugin_name: str) -> None:
        """精准卸载单个插件的服务商（删除/禁用路径），不波及他插件

        只注销目标来源，再恢复被其覆盖的同名服务商。
        """
        with ExitStack() as cleanup, self._scan_lock, _entry_session(self._registry, cleanup) as pending:
            self._indexes.pop(plugin_name, None)
            names = self._plugin_provider_names(plugin_name)
            removed_root = self._root_of_plugin(plugin_name)
            removed_rank = _roots_service.ROOT_KIND_PRIORITY.get(_roots_service.root_kind(removed_root), 0)
            if names:
                self._registry.clear_source(f"plugin:{plugin_name}")
                for n in names:
                    self._root_tracker.pop(n, None)
                logger.info(f"[ProviderWatcher] 注销插件服务商: {sorted(names)} ({plugin_name})")
            # 摘除该插件的服务商模块引用（与 tool loader 对齐）：不清理则旧模块
            # 对象及其模块级单例在进程内滞留，重装时命中旧缓存。
            _purge_provider_modules(plugin_name)
            # 跨根覆盖恢复只检查曾声明过这些名字的入口。
            self._restore_lower_roots(removed_rank, names, pending)

    def reload_plugin(self, plugin_name: str) -> bool:
        """在独立表完成该插件全部模块的注册。失败时保留旧表、模块与来源记录。"""
        if not plugin_name or Path(plugin_name).name != plugin_name or plugin_name in (".", ".."):
            return False
        if (
            not _is_plugin_enabled(plugin_name)
            or not _is_component_enabled(plugin_name)
            or _is_plugin_load_blocked(plugin_name)
        ):
            self.unload_plugin(plugin_name)
            return True

        with ExitStack() as cleanup, self._scan_lock, _entry_session(self._registry, cleanup) as pending:
            source = f"plugin:{plugin_name}"
            before = self._registry.snapshot()
            old_names = {n for n, p in before.items() if p.source == source}
            journal = {}
            rank = _roots_service.ROOT_KIND_PRIORITY.get(_roots_service.root_kind(self._root_of_plugin(plugin_name)), 0)
            try:
                from ..dependencies import extensions_manager

                manager = extensions_manager()
                selected = manager.get_plugin(plugin_name) if manager.is_initialized() else None
                paths = [
                    (Path(root), path)
                    for root in self._roots
                    for _, path in _iter_provider_modules(Path(root), only=plugin_name)
                ]
                index, sources = _ProviderIndex.read(plugin_name, paths)
                keep = index.reusable(self._indexes.get(plugin_name), before, old_names) if index else {}
                # 增量分支的文件集合已核对，所有替换都记入 journal，无须扫描整个解释器。
                old_modules = {} if keep else _owned_provider_modules(plugin_name)
                registered = {name for names in keep.values() for name in names}
                candidate = self._registry.stage_reload(source, before, registered)
                roots = {n: root for n, root in self._root_tracker.items() if n not in old_names or n in registered}
                checked = {}
                for root, path in paths:
                    if keep and (path in keep or path not in self._indexes[plugin_name].entries):
                        # 文件集合与所有辅助源码均已核对，非入口无需重复执行加载器。
                        continue
                    raw = sources[path] if path in sources else _provider_bytes(path)
                    checked[path] = index.digests[path] if index else sha256(raw).digest()
                    names = _run_register(
                        candidate,
                        plugin_name,
                        path,
                        root,
                        roots,
                        pending=pending,
                        strict=True,
                        source=raw.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n"),
                        journal=journal,
                        selected=selected,
                    )
                    registered.update(names)
                    if index and names:
                        index.entries[path] = names
                if index:
                    index.entries.update(keep)
                    index.modules.update({key: weakref.ref(new) for key, (_, new) in journal.items()})
                    if not index.intact():
                        raise RuntimeError(f"{plugin_name} 服务商入口在试载期间已改变")
                    try:
                        index.identities = {
                            name: weakref.ref(item)
                            for name, item in candidate.snapshot().items()
                            if item.source == source
                        }
                    except TypeError:
                        index = None  # 自定义定义不支持弱引用时保留完整试载语义。
                if any(sys.modules.get(key) is not new for key, (_, new) in journal.items()):
                    raise RuntimeError(f"{plugin_name} 服务商入口在试载期间被替换")
                if any(scope.closed for scope in pending):
                    raise RuntimeError(f"{plugin_name} 服务商入口在试载期间已卸载")
                # register 可重入，不能把注册期间已被替换的文件或旧授权发布给读者。
                if any(sha256(_provider_bytes(path)).digest() != digest for path, digest in checked.items()):
                    raise RuntimeError(f"{plugin_name} 服务商入口在注册期间再次保存")
                if selected is not None and not manager.component_is_current(selected, "providers"):
                    raise RuntimeError(f"{plugin_name} 服务商清单或启用状态在注册期间改变")
                self._registry.publish_reload(source, before, candidate)
            except Exception:
                _rollback_provider_modules(journal)
                logger.exception("[ProviderLoader] {} 试载失败，保留原服务商", plugin_name)
                return False
            self._root_tracker = roots
            if index:
                self._indexes[plugin_name] = index
            else:
                self._indexes.pop(plugin_name, None)
            for key, module in old_modules.items():
                if sys.modules.get(key) is module:
                    sys.modules.pop(key, None)
            # 仅在有名字腾出时才可能需要补回被覆盖的低等级根。
            if old_names - registered:
                self._restore_lower_roots(rank, old_names - registered, pending)
            return True

    def start(self, poll_interval: float = 2.0) -> None:
        """[已退役] 轮询线程不再启动。

        providers 组件变更改由 backend watchfiles 主链驱动：kernel
        KNOWN_COMPONENTS 已含 providers → _identify_all_components_from_changes
        识别 → builtin_reloaders._reload_providers 调 scan_now。本方法
        保留是为向后兼容旧调用点，空转即可。scan_now() 语义不变。
        """
        return


# ========== 进程级惰性启动 ==========

_provider_watcher: Optional[ProviderWatcher] = None
_provider_watcher_lock = threading.Lock()


def registered_plugins() -> set[str] | None:
    watcher = ensure_provider_watcher()
    return watcher.registered_plugins() if watcher is not None else None


def align_enabled() -> set[str]:
    registry = ProviderRegistry.get_instance()
    registry.ensure_loaded()
    watcher = ensure_provider_watcher()
    if watcher is not None:
        watcher.scan_now()
    return _registered_sources(registry)


def _registered_sources(registry) -> set[str]:
    return {s.removeprefix("plugin:") for s in registry.provider_sources() if s.startswith("plugin:")}


def change_plugin(name: str, enabled: bool) -> bool:
    watcher = ensure_provider_watcher()
    if watcher is None:
        return False
    if enabled:
        return watcher.reload_plugin(name) is not False
    watcher.unload_plugin(name)
    return True


def ensure_provider_watcher() -> Optional[ProviderWatcher]:
    """确保服务商插件热重载 watcher 已启动（进程级一次，幂等）"""
    global _provider_watcher
    if _provider_watcher is not None:
        return _provider_watcher
    with _provider_watcher_lock:
        if _provider_watcher is not None:
            return _provider_watcher
        try:
            _provider_watcher = ProviderWatcher()
            _provider_watcher.start()
            # 收编启动链 warmup 已注册的服务商现状，首扫不再全量卸载重注册
            _provider_watcher.adopt_existing_state()
            logger.info("[ProviderWatcher] 服务商插件热重载 watcher 已启动")
        except Exception as e:
            logger.warning(f"[ProviderWatcher] watcher 启动失败: {e}")
    return _provider_watcher


def warmup_providers() -> Dict[str, Set[str]]:
    """启动期一次性加载全部服务商插件（拉齐 system + user）。

    在 ProviderWatcher.start() 之前调用，保证主程序启动即有完整服务商表。
    """
    registry = ProviderRegistry.get_instance()
    return load_providers(registry=registry)
