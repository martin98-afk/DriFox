# -*- coding: utf-8 -*-
"""
插件工具加载器 — 扫描 plugins/*/tools/*.py 的 register(pool) 入口

约定：
- 插件目录：`plugins/<name>/tools/<tool>.py`
- 在 register(pool) 中调用 pool["tool.provider.register"](name, schema, impl=..., danger=..., **metadata)。
- 危险级别强制校验：register 必须显式声明 danger（registry 层拒绝未声明插件工具）

扫描范围（含系统插件）：
- 工作树 `plugins/`（含 `plugins/system-*/tools/` 系列系统内置工具插件）
- 用户插件目录 `<app_data>/plugins/`

热重载：
- 后台线程轮询签名（path, mtime, size），变更触发全量重扫
- 幂等：重扫按插件名清理已不存在文件的注册
- 并发安全：registry 版本号 + 执行快照（正在执行的工具调用不中断）

优先级：
- 多根遍历按顺序；同名工具「先注册者优先」（工作树 plugins/ 先扫 → system 内置优先）
- 跨根覆盖：user 插件可覆盖 system 插件的同名工具（user > system）；同根或同级按先注册者优先
- 同根内：已被其他插件占用的同名工具不覆盖
"""

from __future__ import annotations

import fnmatch
import hashlib
import importlib.machinery
import importlib.util
import os
import sys
import threading
from contextlib import ExitStack
from pathlib import Path
from types import FunctionType, MethodType, ModuleType
from typing import Callable, Dict, List, Optional, Set, Tuple
from weakref import ReferenceType, ref

from loguru import logger

from drifox_zero.loaders._entrypoint import check_health, execute_entry
from drifox_zero.loaders.registration import contribute
from ..dependencies import roots as _roots_service

_ROOT_KIND_SYSTEM = _roots_service.ROOT_KIND_SYSTEM
from ..toolkit import registry as tools_tool_metadata

ToolRegistry = tools_tool_metadata.ToolRegistry


# 跨根覆盖记账：{plugin_name: {被其覆盖的低等级根同名工具名}}
# 用途：reload/unload 的跨根恢复原为无条件重扫所有低等级根（把 system 根下
# 全部插件工具重新 compile + register 一遍，实测 ~0.6s 且日志刷屏）；有记账后
# 只在目标插件**确实覆盖过**低等级根工具时才重扫。
# 进程级而非 watcher 实例级：启动期 `load_plugin_tools()`（plugins/tool_backend/toolkit/__init__.py）
# 不经 watcher 直接调用，覆盖关系必须落在同一份状态里，否则首次卸载用户插件
# 会因记账为空而漏恢复被覆盖的系统工具。
_CROSS_ROOT_OVERRIDES: Dict[str, Set[str]] = {}


_PLUGIN_ROOTS: List[Path] = _roots_service.load_roots()


def _trial_entries(directory: Path):
    """定向试载不能把 glob 吞掉的读取错误当作删除。保留单文件插件和目录别名。"""
    tools = directory / "tools"
    if tools.is_symlink():
        raise PermissionError("工具目录不能是符号链接")
    try:
        names = fnmatch.filter(os.listdir(tools), "*.py")
    except FileNotFoundError:
        single = directory / f"{directory.name}.py"
        try:
            single.lstat()
        except FileNotFoundError:
            return ()
        return (single,)
    return tuple(sorted(tools / name for name in names if not name.startswith("_")))


def _iter_tool_modules(plugin_root: Path, only: str = ""):
    """遍历插件目录下所有 tools/*.py（含 <name>/tools/ 与 <name>/<name>.py 结构）"""
    if not only and not plugin_root.is_dir():
        return
    from ..dependencies import extensions_manager

    pm = extensions_manager()
    if only:
        selected = pm.get_plugin(only) if pm.is_initialized() else None
        directory = plugin_root / only
        if selected and selected.path.name != only:
            if selected.path.parent.resolve() != plugin_root.resolve():
                return
            directory = selected.path
        if _roots_service.is_selected_plugin_dir(directory):
            for path in _trial_entries(directory):
                yield only, path
        return
    aliases = {p.path: p.name for p in pm.list_plugins() if p.path.name != p.name} if pm.is_initialized() else {}
    candidates = ((d, aliases.get(d, d.name)) for d in _roots_service.ordered_plugin_dirs(plugin_root))
    # 有序列表来自本轮 iterdir，直接复用目录项信息。定向重载仍独立检查磁盘。
    selected_dir = _roots_service.is_selected_plugin_dir
    for plugin_dir, plugin_name in candidates:
        if not plugin_dir.info.is_dir() or not selected_dir(plugin_dir):
            continue
        tools_dir = plugin_dir / "tools"
        if tools_dir.is_dir():
            for py in sorted(tools_dir.glob("*.py")):
                if py.name.startswith("_"):
                    continue
                yield plugin_name, py
        else:
            # 单文件插件：<name>/<name>.py 带 register 入口
            single = plugin_dir / f"{plugin_dir.name}.py"
            if single.exists():
                yield plugin_name, single


class _PluginRegistryProxy:
    """插件注册代理 — 强制注入 source 与 danger 校验。

    临时登记入口只绑定代理的 register 方法。
    - source 强制为 `plugin:<plugin_name>`（忽略插件自报，防伪造 builtin 绕过 danger 校验）
    - danger 仍必须显式声明（裸 registry 的校验继续生效）
    - 同名保护规则（root_kind 优先级）：
        * 同根内：已被其他插件/内置占用时不覆盖（同插件重扫由 watcher 卸载兜底）
        * 跨根：user 插件（高优先级）可覆盖 system 插件（低优先级）的同名工具；
          反向与同级按「先注册者优先」（root_tracker 记录首注册根）
    """

    def __init__(
        self,
        registry: "ToolRegistry",
        plugin_name: str,
        root: Optional[Path] = None,
        root_tracker: Optional[dict] = None,
    ):
        self._registry = registry
        self.binding = None
        self._plugin_name = plugin_name
        self._root = root
        self._root_kind = _roots_service.root_kind(root)
        # root_tracker: {tool_name: 来源根路径}（跨根优先级判定）
        self._root_tracker = root_tracker if root_tracker is not None else {}
        # 本次 register() 实际注册（含覆盖）成功的工具名。
        # 关键：覆盖场景下工具名在注册前后都在 registry（仅 source 变化），
        # 用 after-before diff 会得到空集 → watcher 的 _loaded 记录不到被覆盖
        # 的工具 → 用户插件删除/禁用后系统插件无法恢复。故由 proxy 显式记录。
        self.registered_names: Set[str] = set()
        self.attempted = 0
        self.rejected = False
        self.overrides = _CROSS_ROOT_OVERRIDES

    def register(self, name, schema, impl=None, danger=None, source=None, metadata=None, **meta) -> bool:
        """注册（透传全部元数据：icon/cn_name/group/description/aliases）"""
        self.attempted += 1
        # D10：单个工具被停用 → 不注册（且不让其占用 root_tracker 槽位，
        # 低优先级根的同名工具因此有机会补位）
        if not _is_item_enabled(self._plugin_name, name):
            logger.debug(f"[PluginToolLoader] 工具已停用，跳过注册: {self._plugin_name}:{name}")
            return False
        # 同名工具覆盖判定（root_kind 优先级）
        # - 同根/无 root/首次注册：已被其他插件占用 → 拒绝（先注册者优先；同插件重扫由 watcher 卸载兜底）
        # - 跨根：高等级根（user）可覆盖低等级根（system）的同名工具；同级/反向拒绝
        src_root = self._root_tracker.get(name) if self._root is not None else None
        is_cross_root = src_root is not None and src_root != self._root
        overrode_cross_root = False
        if is_cross_root:
            # 跨根：仅允许高等级覆盖低等级
            if _roots_service.ROOT_KIND_PRIORITY.get(self._root_kind, 0) <= _roots_service.ROOT_KIND_PRIORITY.get(
                _roots_service.root_kind(src_root), 0
            ):
                return False
            # 高等级覆盖：直接放行（existing 来源是低等级根，应被替换；不再走同根保护）
            overrode_cross_root = True
        else:
            # 同根/无 root/首次注册：已被其他插件占用时不覆盖
            existing = self._registry.get(name)
            if existing is not None and existing.source != f"plugin:{self._plugin_name}":
                return False
        # 插件自带图标目录：<plugin>/tools/icons/（深色）+ tools/icons_light/（浅色，icon 自包含）
        icon_dir = ""
        icon_dir_light = ""
        if self._root is not None:
            _icons = Path(self._root) / self._plugin_name / "tools" / "icons"
            if _icons.is_dir():
                icon_dir = str(_icons)
            _icons_light = Path(self._root) / self._plugin_name / "tools" / "icons_light"
            if _icons_light.is_dir():
                icon_dir_light = str(_icons_light)
        # 把 root_kind 注入 metadata（渲染层/卡片用：区分 system / user 来源）
        merged_metadata = dict(metadata or {})
        merged_metadata["_plugin_root_kind"] = self._root_kind
        ok = self._registry.register(
            name,
            schema,
            impl=impl,
            danger=danger,
            icon=meta.get("icon", ""),
            icon_dir=icon_dir,
            icon_dir_light=icon_dir_light,
            cn_name=meta.get("cn_name", ""),
            group=meta.get("group", ""),
            description=meta.get("description", ""),
            aliases=meta.get("aliases"),
            team_only=meta.get("team_only", False),
            render=meta.get("render"),
            render_mode=meta.get("render_mode", ""),
            preview=meta.get("preview"),
            result_view=meta.get("result_view"),
            summarize=meta.get("summarize"),
            keep_in_content=bool(meta.get("keep_in_content", False)),
            source=f"plugin:{self._plugin_name}",
            metadata=merged_metadata,
            **({"_entry_binding": self.binding} if self.binding is not None else {}),
        )
        if ok:
            self.registered_names.add(name)
            if self._root is not None:
                self._root_tracker[name] = self._root
            if overrode_cross_root:
                # 记账：该插件确实顶掉了低等级根的同名工具，注销时需重扫低等级根恢复
                self.overrides.setdefault(self._plugin_name, set()).add(name)
        else:
            self.rejected = True
        return ok


class _ToolSourceLoader(importlib.machinery.SourceFileLoader):
    """支持工具通过标准 source_to_code 接口复用当前目录内的辅助模块预编译结果。"""

    def source_to_code(self, data, path, *, _optimize=-1):
        if type(data) is bytes and type(path) is str and _optimize == -1:
            child = Path(path)
            if child.parent == Path(self.path).parent and child.name.startswith("_") and child.suffix == ".py":
                from ..dependencies import tool_preflight

                code = tool_preflight.take_child_code(child, data)
                if code is not None:
                    return code
        return super().source_to_code(data, path, _optimize=_optimize)


class _RecentCode:
    """只持有最近一次成功试载的纯编译产物。上限按源码计算，不缓存模块、回调或授权。"""

    def __init__(self):
        self.items = {}
        self.remaining = 2 * 1024 * 1024

    def remember(self, path, source, code):
        if len(self.items) >= 64 or len(source) < 4096 or len(source) > self.remaining:
            return
        size = len(source) if source.isascii() else len(source.encode())
        if size <= self.remaining:
            self.remaining -= size
            self.items[str(path)] = source, code

    def lookup(self, path, source):
        item = self.items.get(str(path))
        return item[1] if item and item[0] == source else None


class _ToolTrial:
    """只持有本轮扫描的来源、入口集合和源码摘要。注册期间再次保存时丢弃整批候选。"""

    def __init__(self, name, roots, recent=None):
        from ..dependencies import extensions_manager

        self.name = name
        self.roots = tuple(map(Path, roots))
        self.manager = extensions_manager()
        self.selected = self._selected()
        self.entries = self._entries()
        self.digests = {}
        enabled = os.environ.get("PLUGIN_CODE_CACHE") != "0"
        self.recent = recent if enabled else None
        self.compiled = _RecentCode() if enabled else None

    def _selected(self):
        return self.manager.get_plugin(self.name) if self.manager.is_initialized() else None

    def _entries(self):
        return tuple((root, path) for root in self.roots for _, path in _iter_tool_modules(root, only=self.name))

    def check_origin(self, directory=None):
        plugin = self.selected
        if plugin is None:
            current = self._selected() is None and _is_plugin_enabled(self.name) and _is_component_enabled(self.name)
        else:
            current = (
                directory is None or plugin.path == directory or plugin.path.resolve() == directory.resolve()
            ) and self.manager.component_is_current(plugin, "tools")
        if not current:
            raise RuntimeError("工具来源、启用状态或清单已改变")

    def verify(self, names):
        from drifox_zero.loaders._source_file import read_entry_text

        if self._entries() != self.entries:
            raise RuntimeError("工具入口集合已改变")
        for path, digest in self.digests.items():
            if hashlib.sha256(read_entry_text(path).encode()).digest() != digest:
                raise RuntimeError(f"工具源码已改变: {path.name}")
        enabled = _tool_item_gate() if len(names) > 1 else _is_item_enabled
        if any(not enabled(self.name, name) for name in names):
            raise RuntimeError("工具已停用")
        self.check_origin()


def _load_module(plugin_name: str, path: Path, root_kind: str = "", *, strict=False, trial=None, source=None):
    """加载插件工具模块（唯一模块名，避免命名冲突）。

    显式 compile 绕过 SourceFileLoader 的 __pycache__ 缓存：
    Windows 文件系统 mtime 精度低，快速写入后 exec 可能误复用旧 pyc
    （热重载内容不更新）——直接读文件编译最可靠。
    """
    try:
        from drifox_zero.loaders._source_file import read_entry_text

        if source is None:
            source = read_entry_text(path)
    except (OSError, SyntaxError, UnicodeError) as e:
        if strict:
            raise
        logger.warning(f"[PluginToolLoader] 读取/编译失败 {path}: {e}")
        return None
    # P1b：parse-once 聚合门——sys.modules 声明式放行判定 + register 入口检查
    # + 危险 import 审计，共享单次 ast.parse（原为 3 次独立解析）。
    # [SAFETY] 事故复盘 2026-08-22：自测脚本落入 tools/ 其模块级
    # sys.modules.update 覆盖真模块导致全局导入崩溃——聚合门沿用同一拒载面。
    # 文件名快速过滤（test_*/conftest）保留在调用侧（与原 _is_tool_entry_module 一致）。
    name = path.name
    if name.startswith("test_") or name.endswith("_test.py") or name == "conftest.py":
        return None
    from drifox_zero.loaders._ast_guard import guard_plugin_source
    from ..dependencies import tool_preflight

    if trial is not None:
        trial.digests[path] = hashlib.sha256(source.encode()).digest()
    code = tool_preflight.take_tool_code(path, source)

    # 声明式放行：与 ui loader（ui_plugin_registry）同口径——插件在 plugin.json
    # 声明的 module_prefixes 允许注册自有共享模块（如 assistant_hub_manager）。
    # 历史缺口：此处漏传 → 插件工具按声明注册即被拒载，而热重载 purge 又按同一
    # 声明摘除，摘除方与放行方不对称（tools 重载后共享模块进不了 sys.modules）。
    from drifox_zero.contracts.manifest_schema import host_module_prefixes

    directory = path.parent.parent if path.parent.name == "tools" else path.parent
    selected = trial.selected if trial is not None else None
    try:
        prefixes = host_module_prefixes(directory, selected)
    except PermissionError as exc:
        if strict:
            raise
        logger.warning("[PluginToolLoader] 跳过 {}: {}", path, exc)
        return None
    guard, parsed = guard_plugin_source(
        source,
        path,
        require_register=True,
        component="PluginToolLoader",
        allowed_sys_modules=prefixes,
        plugin_dir=directory,
    )
    if guard.syntax_error or guard.rejected_writes:
        if strict:
            raise ImportError(f"工具模块校验未通过: {path}")
        # 拒载原因已由聚合门按行号输出 warning
        return None
    if not guard.has_register:
        logger.debug(f"[PluginToolLoader] 跳过非工具入口文件（无 register 函数）: {path}")
        return None
    if guard.dangerous_imports:
        # A4：危险 import 审计（仅日志告警，不拒载）
        _audit_detail = "; ".join(f"line {ln}: {sym}" for ln, sym in guard.dangerous_imports)
        logger.warning(
            f"[PluginToolLoader] [AST审计] 插件 {plugin_name} 工具模块含模块级危险 import"
            f"（已放行，仅告警）: {_audit_detail} ({path}) kind={root_kind or 'unknown'}"
        )
    # [PERF] 编译产物跨进程缓存：compile 与源码体积线性相关（实测约 120 ns/byte，
    # 19 个工具模块合计 35~38ms），是 load_plugin_tools 的主要成本；exec 本身只占 3.8ms。
    # 缓存键用源码 sha256 + 解释器版本 + schema，**不用 mtime**——本函数上方注释
    # 记录的 pyc 事故正是 mtime 精度不足导致误复用旧字节码，自建缓存不能重蹈。
    from ..dependencies import code_cache

    if code is None and trial is not None and trial.recent is not None:
        code = trial.recent.lookup(path, source)
    if code is None:
        from types import CodeType

        code, _hit = code_cache.get_code(source, str(path))
        if not isinstance(code, CodeType):
            raise ImportError(f"工具编译产物无效: {path}")
        code_cache.schedule_flush()
        if path.parent.name == "tools" and "__drifox_demand__" not in source:
            code = tool_preflight.split_tool(parsed, code)
    if trial is not None and trial.compiled is not None:
        trial.compiled.remember(path, source, code)
    # 入口及延迟调用都绑定到这一代工具。试载线程拿到候选作用域，旧工具仍持有原作用域。
    from drifox_zero.capabilities.registry import CapabilityRegistry

    scope = CapabilityRegistry.get_instance().scope_for(plugin_name, "tool")
    # 验证和编译成功后才占用模块名。dataclass 要求 exec 前已能在 sys.modules 找到本模块。
    with _module_lock:
        base = f"_plugin_tool_{plugin_name}_{path.stem}"
        mod_name = base
        previous = sys.modules.get(mod_name)
        refs = _module_refs.get(plugin_name, {})
        suffix = 0
        while previous is not None and (mod_name not in refs or refs[mod_name]() is not previous):
            suffix += 1
            mod_name = f"{base}@{len(plugin_name)}.{suffix}"
            previous = sys.modules.get(mod_name)
        loader = _ToolSourceLoader(mod_name, str(path)) if "source_to_code" in source else None
        spec = importlib.util.spec_from_file_location(mod_name, path, loader=loader)
        if spec is None or spec.loader is None:
            if strict:
                raise ImportError(str(path))
            logger.warning(f"[PluginToolLoader] 无法加载 {path}")
            return None
        module = importlib.util.module_from_spec(spec)
        module.__dict__["__builtins__"] = __builtins__
        module.__dict__["__drifox_tool_owner__"] = plugin_name
        module.__dict__["__drifox_tool_scope__"] = ref(scope)
        sys.modules[mod_name] = module
        _module_refs.setdefault(plugin_name, {})[mod_name] = ref(module)
    try:
        from ..dependencies import bind_imports

        bind_imports(module, directory)
        if trial is None:
            from ..dependencies import extensions_manager

            manager = extensions_manager()
            selected = manager.get_plugin(plugin_name) if manager.is_initialized() else None
        from ._independent_tools import EntryBinding

        binding = EntryBinding.create(selected, path, module, source, scope, trial is None)
        if trial is not None:
            trial.check_origin(directory)
        if isinstance(code, tuple):
            from ._deferred_tools import DeferredTools

            code, payloads = code
            vars(module)["__drifox_demand__"] = DeferredTools(vars(module), payloads)
        execute_entry(code, module)
        vars(module)["__drifox_entry_binding__"] = binding
    except BaseException:
        with _module_lock:
            if sys.modules.get(mod_name) is module:
                _forget_modules(plugin_name, {mod_name: module})
                if previous is not None:
                    _restore_modules(plugin_name, {mod_name: previous})
        raise
    return module


def _is_plugin_enabled(plugin_name: str) -> bool:
    """按插件启用状态过滤工具加载（P0-1：修复安全边界失效）。

    统一以 Settings.enabled_plugins 为准（与 PluginManager.is_enabled 同源）。
    关键：不能依赖 pm.is_initialized()——真实启动链中 plugins.tool_backend.toolkit 在
    backend.initialize（pm.initialize 唯一调用点）之前即被导入并加载工具，
    此时 pm 恒未初始化。故 pm 未初始化时直接读 Settings（import 期可用）。

    语义对齐 PluginManager 其他组件（commands/agents/skills/mcp 均以
    enabled_plugins 集合为准）：插件被 Settings 禁用后其工具不再注册。

    边界情形：
    - pm 已初始化且插件无 manifest（裸 tools/ 目录）→ 默认启用（不受插件启停管理）
    - 从未配置 enabled_plugins（真·首次启动，pm 尚未填充全部插件）→ 全部启用，
      对齐 _restore_enabled_from_settings「新发现插件默认启用」语义
    """
    try:
        from ..dependencies import extensions_manager

        pm = extensions_manager()
        if pm.is_initialized():
            if not pm.has_plugin(plugin_name):
                return True
            return pm.is_enabled(plugin_name)
        # pm 未初始化（真实启动链）：Settings 在 import 期可用
        from ..dependencies import base_settings

        cfg = base_settings()
        saved = cfg.enabled_plugins.value or []
        disabled = cfg.disabled_plugins.value or []
        # 从未配置 enabled 且从未禁用（真·首次启动）→ 全部启用，对齐 _restore 语义
        if not saved and not disabled:
            return True
        return plugin_name in saved
    except Exception as e:
        logger.warning(f"[PluginToolLoader] 插件启用状态检查失败，默认加载 {plugin_name}: {e}")
        return True


def _is_plugin_load_blocked(plugin_name: str) -> bool:
    """P1/P2：检查插件是否被版本/平台门禁拦截（load_blocked）。

    拦截的插件其工具不进 registry——已注册过的会在后续重扫中被清理。
    """
    return _roots_service.is_plugin_load_blocked(plugin_name, log_tag="[PluginToolLoader]")


def _is_component_enabled(plugin_name: str, component: str = "tools") -> bool:
    """按组件级禁用集过滤工具加载（D9：插件内部 tools 子项开关）。

    与 _is_plugin_enabled 同源策略：直接读 Settings（import 期可用，不依赖
    pm 初始化状态）。组件未禁用即启用；读取失败默认加载（与 _is_plugin_enabled 对齐）。
    """
    try:
        from ..dependencies import base_settings

        disabled = base_settings().disabled_plugin_components.value or []
        return f"{plugin_name}:{component}" not in set(disabled)
    except Exception as e:
        logger.warning(f"[PluginToolLoader] 组件启停检查失败，默认加载 {plugin_name}: {e}")
        return True


def _tool_item_gate():
    """只为一次无插件回调的遍历读取开关，注册和自检之后必须另取最新集合。"""
    from ..dependencies import base_settings

    try:
        disabled = frozenset(base_settings().disabled_plugin_components.value or ())
    except Exception:
        return _is_item_enabled

    def enabled(plugin_name, item_id):
        return f"{plugin_name}:tools" not in disabled and f"{plugin_name}:tools:{item_id}" not in disabled

    return enabled


def _is_item_enabled(plugin_name: str, item_id: str, component: str = "tools") -> bool:
    """按细项级禁用集过滤单个工具的注册（D10：只关掉某一个工具）

    语义：整类停用 ⇒ 其下全部工具停用；整类启用时再看该工具自身。
    与 _is_component_enabled 同源策略：直接读 Settings，失败默认加载。

    选择在**注册阶段**过滤而非执行阶段，是为了让下游（LLM schema、工具执行、
    权限卡片、危险等级统计）自动保持一致——工具不在 registry 里，
    所有消费方自然都看不到它。
    """
    try:
        from ..dependencies import base_settings

        disabled = set(base_settings().disabled_plugin_components.value or [])
        if f"{plugin_name}:{component}" in disabled:
            return False
        return f"{plugin_name}:{component}:{item_id}" not in disabled
    except Exception as e:
        logger.warning(f"[PluginToolLoader] 细项启停检查失败，默认加载 {plugin_name}:{item_id} ({e})")
        return True


def _run_register(
    registry: ToolRegistry,
    plugin_name: str,
    py_path: Path,
    root: Path,
    root_tracker: Dict[str, Path],
) -> Set[str]:
    """执行单个工具文件的 register，返回本次实际注册（含覆盖）的工具名集合

    注意：返回集是 proxy.registered_names（显式记录），而非 after-before diff——
    覆盖场景（工具已存在、仅替换 source/impl）下 diff 为空集，会导致 watcher
    的 _loaded 漏记被覆盖工具，用户插件删除后系统插件无法恢复。
    """
    module = _load_module(plugin_name, py_path, root_kind=_roots_service.root_kind(root))
    return _register_module(registry, plugin_name, module, root, root_tracker)


def _register_module(registry, plugin_name, module, root, root_tracker) -> Set[str]:
    register_fn = getattr(module, "register", None) if module else None
    if not callable(register_fn):
        return set()
    proxy = _PluginRegistryProxy(registry, plugin_name, root=root, root_tracker=root_tracker)
    proxy.binding = vars(module).get("__drifox_entry_binding__")
    try:
        from drifox_zero.capabilities.registry import CapabilityRegistry

        scope = CapabilityRegistry.get_instance().scope_for(plugin_name, "tool")
        contribute("tools", scope, register_fn, proxy.register)
        if proxy.binding is not None and not proxy.rejected and proxy.attempted == len(proxy.registered_names):
            proxy.binding.registered = frozenset(proxy.registered_names)
    except Exception:
        # 部分成功回滚：异常在第 N 个注册时抛出，此前已注册的工具需逐一注销，
        # 避免失败插件留下半套工具污染 registry（含覆盖的工具，proxy 已记录）
        for name in proxy.registered_names:
            reg = registry.get(name)
            if reg is not None and reg.source == f"plugin:{plugin_name}":
                registry.unregister(name)
                logger.warning(f"[PluginToolLoader] 回滚部分注册工具: {name} ({plugin_name})")
            _CROSS_ROOT_OVERRIDES.get(plugin_name, set()).discard(name)
        if proxy.binding is not None:
            proxy.binding.scope.close()
        raise  # 保持 load_plugin_tools 既有 warning 语义（loaded 不含该插件）
    new_tools = proxy.registered_names
    if new_tools:
        logger.debug(f"[PluginToolLoader] 插件 {plugin_name} 注册工具: {sorted(new_tools)}")
    return new_tools


def load_plugin_tools(
    registry: Optional[ToolRegistry] = None,
    plugin_roots: Optional[List[Path]] = None,
    root_tracker: Optional[Dict[str, Path]] = None,
) -> Dict[str, Set[str]]:
    """扫描并注册全部插件工具（含系统插件）。

    Args:
        root_tracker: 跨根覆盖追踪表（{tool_name: 首注册根}）。watcher 传入
            同一 dict 以持久跨次 scan 的覆盖状态；测试可传 None 取一次性。

    Returns:
        {plugin_name: {tool_name, ...}} — 本次加载的插件工具映射
    """
    loaded: Dict[str, Set[str]] = {}
    for _ in _load_steps(loaded, registry, plugin_roots, root_tracker):
        pass
    return loaded


def subscribe_reloads(callback) -> bool:
    watcher = ensure_plugin_tool_watcher()
    if watcher is None:
        return False
    watcher.on_tools_reloaded(callback)
    return True


def registered_plugins() -> set[str] | None:
    watcher = ensure_plugin_tool_watcher()
    return watcher.registered_plugins() if watcher is not None else None


def align_enabled() -> set[str] | None:
    watcher = ensure_plugin_tool_watcher()
    if watcher is None:
        return None
    watcher.scan_now(force=False)
    return watcher.loaded_plugins()


def change_plugin(name: str, enabled: bool, *, incremental=False, notify=False) -> bool:
    """重载、注销和通知归属同一个工具加载器，调用方不持有 watcher。"""
    watcher = ensure_plugin_tool_watcher()
    if watcher is None:
        return False
    if not enabled:
        watcher.unload_plugin(name)
        return True
    options = {"incremental": True} if incremental else {}
    if watcher.reload_plugin(name, **options) is False:
        return False
    if notify:
        watcher._notify_reloaded()
    return True


def startup_steps():
    from ..toolkit import startup_tool_steps

    return startup_tool_steps()


def _load_steps(loaded, registry=None, plugin_roots=None, root_tracker=None):
    registry = registry or ToolRegistry.get_instance()
    roots = plugin_roots if plugin_roots is not None else _PLUGIN_ROOTS
    if root_tracker is None:
        root_tracker = {}  # tool_name -> 来源根（跨根优先级）
    # 禁用类跳过改为函数级收集、末尾各汇总一条：同一插件的 N 个工具模块
    # 逐条打 INFO（实测 self-evolver×7 / ssh-toolkit×4）纯噪音
    disabled_skipped: set = set()
    component_skipped: set = set()

    for root in roots:
        for plugin_name, py_path in _iter_tool_modules(Path(root)):
            # P0-1：安全边界——插件被 Settings 禁用后其工具不再注册
            if not _is_plugin_enabled(plugin_name):
                disabled_skipped.add(plugin_name)
                continue
            # D9：组件级禁用——tools 子项被关后不再注册
            if not _is_component_enabled(plugin_name):
                component_skipped.add(plugin_name)
                continue
            # P1/P2：版本/平台门禁——load_blocked 插件不加载其工具
            if _is_plugin_load_blocked(plugin_name):
                logger.warning(f"[PluginToolLoader] 跳过被门禁拦截插件的工具: {plugin_name}")
                continue
            try:
                new_tools = _run_register(registry, plugin_name, py_path, Path(root), root_tracker)
                loaded.setdefault(plugin_name, set()).update(new_tools)
            except Exception as e:
                logger.warning(f"[PluginToolLoader] 插件 {plugin_name} register 失败: {e}")
            yield None
    if disabled_skipped:
        logger.debug(f"[PluginToolLoader] 跳过已禁用插件的工具: {', '.join(sorted(disabled_skipped))}")
    if component_skipped:
        logger.debug(f"[PluginToolLoader] 跳过 tools 组件已禁用的插件: {', '.join(sorted(component_skipped))}")


# 冷启动与 watcher 共用精确索引，避免每个工具试载都复制解释器的整张模块表。
_module_refs: dict[str, dict[str, ReferenceType[ModuleType]]] = {}
_module_lock = threading.RLock()


def _owned_modules(plugin_name: str) -> dict[str, ModuleType]:
    with _module_lock:
        return {
            key: module
            for key, weak in _module_refs.get(plugin_name, {}).items()
            if (module := weak()) is not None and sys.modules.get(key) is module
        }


def _forget_modules(plugin_name: str, modules: dict[str, ModuleType]) -> int:
    with _module_lock:
        refs = _module_refs.get(plugin_name, {})
        removed = 0
        for key, module in modules.items():
            if key in refs and refs[key]() is module:
                del refs[key]
                if sys.modules.get(key) is module:
                    del sys.modules[key]
                    removed += 1
        if not refs:
            _module_refs.pop(plugin_name, None)
        return removed


def _restore_modules(plugin_name: str, modules: dict[str, ModuleType]) -> None:
    with _module_lock:
        for key, module in modules.items():
            if sys.modules.setdefault(key, module) is module:
                _module_refs.setdefault(plugin_name, {})[key] = ref(module)


def _purge_tool_modules(plugin_name: str) -> int:
    with _module_lock:
        removed = _forget_modules(plugin_name, _owned_modules(plugin_name))
        _module_refs.pop(plugin_name, None)
        return removed


def _retire_tools(entries, retained, modules):
    """旧回合退出且卸载钩子完成后，按入口显式约定打断私有模块的函数引用环。"""
    _dispose(entries, retained)
    if not modules:
        return
    active = set()
    for reg in retained:
        for fn in (reg.impl, reg.metadata.get("on_plugin_unload")):
            if type(fn) is MethodType:
                fn = fn.__func__
            if type(fn) is FunctionType:
                active.add(id(fn.__globals__))
    for key, module in modules:
        namespace = vars(module)
        if sys.modules.get(key) is module or id(namespace) in active:
            continue
        if namespace.get("__drifox_release_globals__") is True:
            namespace.clear()


def _dispose(entries, retained=()):
    """共享的管理器只释放一次，仍由新版本持有时不关闭。"""

    def identity(fn):
        return (id(getattr(fn, "__self__", None)), id(getattr(fn, "__func__", fn)))

    retained = tuple(retained)
    entries = tuple(entries)
    keep = {getattr(reg, "_entry_binding", None) for reg in retained}
    seen = {identity(reg.metadata.get("on_plugin_unload")) for reg in retained}
    for entry in entries:
        fn = entry.metadata.get("on_plugin_unload")
        if not callable(fn) or identity(fn) in seen:
            continue
        seen.add(identity(fn))
        try:
            fn()
        except (Exception, SystemExit) as exc:
            logger.warning("回收工具 {} 资源失败: {}", entry.name, exc)
    for binding in {getattr(entry, "_entry_binding", None) for entry in entries} - keep:
        if binding is not None:
            binding.scope.close()


def unload_plugin_tools(
    plugin_name: str,
    tool_names: Set[str],
    registry: Optional[ToolRegistry] = None,
    root_tracker: Optional[Dict[str, Path]] = None,
) -> None:
    """注销指定插件的工具（热重载/插件卸载时调用，幂等）

    Args:
        root_tracker: 跨根覆盖追踪表。注销成功后同步清理对应条目——
            工具已从 registry 移除，旧「来源根」记录会误导后续重扫
            （如用户插件删除后，残留的 read→user_root 会挡住 system 恢复）。
    """
    registry = registry or ToolRegistry.get_instance()
    # 同步清理该插件的 schema 过滤器（禁用/卸载/热重载路径统一走这里，防残留）
    try:
        registry.unregister_schema_filter(plugin_name)
    except Exception as e:
        logger.warning(f"[PluginToolLoader] 清理插件 schema 过滤器失败: {plugin_name} {e}")
    for name in tool_names:
        reg = registry.get(name)
        if reg is not None and reg.source == f"plugin:{plugin_name}":
            registry.unregister(name)
            if root_tracker is not None:
                root_tracker.pop(name, None)
            logger.debug(f"[PluginToolLoader] 注销插件工具: {name} ({plugin_name})")
    # 兜底：运行时经能力池 tool.register 注册的工具不在 tool_names 清单里，
    # 只能按 source 反查清掉，否则会残留指向已卸载插件代码的工具。
    try:
        extra = registry.unregister_by_source(f"plugin:{plugin_name}")
        if extra:
            logger.debug(f"[PluginToolLoader] 按来源清理能力池注册工具 {extra} 个: {plugin_name}")
    except Exception as e:  # noqa: BLE001 - 清理失败不阻断卸载
        logger.warning(f"[PluginToolLoader] 按来源清理工具失败: {plugin_name} {e}")
    # 记账同步清理：本插件已不再持有任何工具，其覆盖关系随之失效
    _CROSS_ROOT_OVERRIDES.pop(plugin_name, None)


class PluginToolWatcher:
    """插件工具热重载 watcher：全量重扫 + 单插件精准卸载/重载。

    用法：:
        watcher = PluginToolWatcher()
        watcher.scan_now()          # 全量重扫（启动对齐 / 插件启停）
        watcher.unload_plugin("x")  # 精准卸载单插件（删除路径，不波及他插件）
        watcher.reload_plugin("x")  # 精准重载单插件（安装/更新路径，不波及他插件）

    单插件精准路径的跨根覆盖恢复：注销目标插件工具后，对更低等级根重扫
    一次，被其覆盖的同名工具按 root_kind 优先级自然恢复（见 _restore_lower_roots）。
    """

    def __init__(self, registry: Optional[ToolRegistry] = None, roots: Optional[List[Path]] = None):
        self._registry = registry or ToolRegistry.get_instance()
        self._roots = roots if roots is not None else _PLUGIN_ROOTS
        self._loaded: Dict[str, Set[str]] = {}  # plugin_name -> tool_names（当前生效）
        self._root_tracker: Dict[str, Path] = {}  # tool_name -> 来源根（跨根优先级）
        self._entry_indices = {}
        self._recent = None
        self._scan_lock = threading.Lock()  # 重扫互斥（UI 触发 + 轮询线程并发安全）
        # 热重载完成监听（轮询检测到变更并完成重扫后触发，后台线程回调）
        # 用途：UI 弹风险通知等。仅 watcher 轮询路径触发，
        # 显式 scan_now()（启动对齐 / 插件启停）不触发——那些场景用户已知情。
        self._reload_listeners: List[Callable[[], None]] = []

    def loaded_plugins(self) -> set[str]:
        """只报告已实际注册工具的插件，供启动回执使用。"""
        return {name for name, items in self._loaded.copy().items() if items}

    def registered_plugins(self) -> set[str]:
        """按工具来源补齐其他路径直接写入注册表的条目。"""
        names = self.loaded_plugins()
        for tool in self._registry.list():
            if isinstance(tool.source, str) and tool.source.startswith("plugin:"):
                names.add(tool.source.removeprefix("plugin:"))
        return names

    def _align_enabled(self, cleanup: ExitStack) -> None:
        """启动对齐只处理来源差异。保留导入时已经注册的工具、能力池与过滤器。"""
        from ..dependencies import extensions_plugin_management

        # 保持发现阶段的拓扑顺序。单文件插件也可能提供 register 入口。
        roots = {}
        disk: dict[str, dict[str, Path]] = {}
        for root in map(Path, self._roots):
            kind = _roots_service.root_kind(root)
            roots.setdefault(kind, root)
            for name, path in _iter_tool_modules(root):
                if not name or Path(name).name != name or name in (".", ".."):
                    continue
                target = path.parent if path.parent.name == "tools" else path
                disk.setdefault(name, {}).setdefault(kind, target)
        expected = {
            name
            for name in disk
            if _is_plugin_enabled(name) and _is_component_enabled(name) and not _is_plugin_load_blocked(name)
        }
        active: dict[str, set[str]] = {}
        for entry in self._registry.list():
            if not isinstance(entry.source, str) or not entry.source.startswith("plugin:"):
                continue
            owner = entry.source.removeprefix("plugin:")
            kind = entry.metadata.get("_plugin_root_kind")
            # UI 通过 tool.register 动态注册的工具不由启动扫描管理。
            if kind is None:
                if entry.name not in self._loaded.get(owner, ()):
                    continue
                kind = _roots_service.root_kind(self._root_tracker.get(entry.name))
            active.setdefault(owner, set()).add(kind)
            self._loaded.setdefault(owner, set()).add(entry.name)
            if kind in roots:
                self._root_tracker.setdefault(entry.name, roots[kind])

        for name in sorted(self._loaded.keys() - expected):
            self._unload_locked(name, cleanup)
        for name, sources in disk.items():
            if name not in expected or active.get(name) == sources.keys():
                continue
            if name in active:
                # 插件发现后选中的根已改变，不能继续保留旧来源的权限和回调。
                self._unload_locked(name, cleanup)
            # 纯辅助脚本没有工具入口，不能用空的注册表替换 UI 动态工具。
            if any(extensions_plugin_management.has_tool_register(target) for target in sources.values()):
                self._reload_locked(name, cleanup)

    def scan_now(self, force: bool = True) -> None:
        """全量重扫：先注销已加载插件的全部工具，再全量重新注册（幂等）。

        force=False 用于启动对齐，只装卸缺失或失效的来源，不重跑已对齐的插件。
        默认 force=True 强制读取全部源码。已知目标的源码编辑使用 reload_plugin。

        ⚠️ 修复：旧实现用「注册前后 diff（after-before）」记录 _loaded，
        热更新场景（工具已注册、文件内容变更）diff 为空集，导致 _loaded
        记录丢失 → 后续删除文件时无法注销残留工具。改为先注销再全量重扫，
        _loaded 始终等于 registry 中该插件的实际工具集。

        ⚠️ 跨根覆盖追踪：传入 watcher 自己的 _root_tracker，使 user→system
        的覆盖关系跨多次 scan 持续生效（否则每次 scan 都新建 root_tracker，
        跨根保护失效，用户覆盖会被还原）。
        """
        with self._registry.notify_batch(), ExitStack() as cleanup, self._scan_lock:
            if not force:
                self._align_enabled(cleanup)
                return
            # 批量通知合并：注销+全量重扫期内几十次 register/unregister 的
            # 变更通知合并为一次（registry.notify_batch，异常安全），避免
            # UI 重建/缓存失效在热重载时反复排队。
            # 0) 全量重扫会重建覆盖记账，先清空防插件消失后残留孤儿条目
            self._recent = None
            self._entry_indices.clear()
            _CROSS_ROOT_OVERRIDES.clear()
            # 1) 注销已加载插件的全部工具（幂等；执行中的调用不受影响——快照机制）
            sources = {f"plugin:{name}" for name in self._loaded}
            previous = [entry for entry in self._registry.list() if entry.source in sources]
            # 一次遍历清除本次重扫涉及的旧入口，包括已从磁盘删除的文件。
            for key, module in sys.modules.copy().items():
                if key.startswith("_plugin_tool_") and getattr(module, "__drifox_tool_owner__", None) in self._loaded:
                    sys.modules.pop(key, None)
            from drifox_zero.capabilities.registry import CapabilityRegistry

            caps = CapabilityRegistry.get_instance()
            for plugin_name, old_names in self._loaded.items():
                unload_plugin_tools(plugin_name, old_names, self._registry, root_tracker=self._root_tracker)
                caps.release_plugin(plugin_name, surface="tool", cleanup=cleanup)
            # 2) 全量重扫注册（含跨根优先级保护与 enabled 过滤，load_plugin_tools 内部处理）
            try:
                self._loaded = load_plugin_tools(
                    registry=self._registry,
                    plugin_roots=self._roots,
                    root_tracker=self._root_tracker,
                )
            except Exception as e:
                logger.warning(f"[PluginToolWatcher] 全量重扫失败: {e}")
                # 重扫失败：registry 可能已被部分修改，下次 scan 会重新注销+重扫
            finally:
                cleanup.callback(_dispose, previous, self._registry.list())

    def _root_of_plugin(self, plugin_name: str) -> Optional[Path]:
        """反推某插件名所属扫描根（磁盘目录可能已删除）。

        ⚠️ 不能用「set 遍历取首个命中」：`_loaded[plugin_name]` 是 set，其迭代顺序
        随字符串 hash 种子变化。跨根覆盖场景下被覆盖工具的 root_tracker 条目已被
        高等级根改写，但同一插件可能同时留有 system 根注册的工具（未被覆盖的那些），
        取首个命中约 96.6% 概率拿到 system 根 → removed_rank=0 → 无更低根可恢复
        → 卸载 user 版本后 system 版本永久丢失（#16 实测复现）。

        方案 M1：优先委托 PluginManager 权威覆盖关系（它按目录扫描，唯一事实源）；
        pm 不可用时回落「取 rank 最高的根」而非首个。
        """
        # 1) 权威来源：PluginManager 记录的插件归属（info.path 的父目录即扫描根）
        try:
            from ..dependencies import extensions_manager

            pm = extensions_manager()
            if pm.is_initialized():
                info = pm.get_plugin(plugin_name)
                # plugin_type 由扫描时的 base_dir 决定（system 根 / user 根）
                if info is not None and getattr(info, "plugin_type", "") == _roots_service.ROOT_KIND_USER:
                    return Path(info.path).parent
        except Exception as e:
            logger.debug(f"[PluginToolLoader] _root_of_plugin 查询 PluginManager 失败，回落 tracker: {e}")

        # 2) 回落：在 tracker 记录的所有根里取 rank 最高者（不是首个）
        best_root: Optional[Path] = None
        best_rank = -1
        seen: set[Path] = set()
        for name in self._loaded.get(plugin_name, set()):
            r = self._root_tracker.get(name)
            if r is None or r in seen:
                continue
            seen.add(r)
            rank = _roots_service.ROOT_KIND_PRIORITY.get(_roots_service.root_kind(r), 0)
            if rank > best_rank:
                best_rank = rank
                best_root = Path(r)
        return best_root

    def _restore_lower_roots(self, removed_rank: int) -> None:
        """跨根覆盖恢复：重扫比目标根更低等级的所有根（被覆盖方），补注册被覆盖工具

        仅重扫低等级根（如 user 插件卸载后重扫 system 根），其模块的 register
        经 _PluginRegistryProxy 的「先注册者优先」保护：已存在的他插件工具
        不被覆盖，仅补注册因目标插件注销而缺失的同名工具（跨根覆盖恢复）。
        """
        for root in self._roots:
            if _roots_service.ROOT_KIND_PRIORITY.get(_roots_service.root_kind(root), 0) >= removed_rank:
                continue
            low_loaded = load_plugin_tools(
                registry=self._registry,
                plugin_roots=[Path(root)],
                root_tracker=self._root_tracker,
            )
            for pname, names in low_loaded.items():
                self._loaded.setdefault(pname, set()).update(names)

    def unload_plugin(self, plugin_name: str) -> None:
        """精准卸载单个插件工具（删除路径专用，不注销他插件工具）

        与 scan_now 的区别：scan_now 先注销 _loaded 全部插件再全量重注册，
        会波及 system 等无关插件（造成全量卸载+重载抖动）。本方法只注销
        目标插件名下的工具，并从 _loaded 移除其记录。

        跨根覆盖恢复：若被删插件位于高等级根（如 user 覆盖 system 同名工具），
        仅精准注销会使被覆盖的低级根工具永久消失。故在注销后，对**所有更低
        等级根**重扫一次（load_plugin_tools 内部按 root_kind 优先级恢复同名工具，
        已存在的他插件工具被「先注册者优先」保护跳过，无副作用）。
        """
        with self._registry.notify_batch(), ExitStack() as cleanup, self._scan_lock:
            self._unload_locked(plugin_name, cleanup)

    def _unload_locked(self, plugin_name: str, cleanup: ExitStack) -> None:
        from drifox_zero.capabilities.registry import CapabilityRegistry

        self._recent = None
        self._entry_indices.pop(plugin_name, None)
        tool_names = set(self._loaded.get(plugin_name, set()))
        # 兜底：_loaded 未跟踪但 registry 残留的同源工具（防御状态漂移）
        for reg in self._registry.list():
            if reg.source == f"plugin:{plugin_name}":
                tool_names.add(reg.name)
        # 在 unload 前（root_tracker 尚未被 pop）捕获被删插件所属根
        removed_root = self._root_of_plugin(plugin_name)
        removed_rank = _roots_service.ROOT_KIND_PRIORITY.get(_roots_service.root_kind(removed_root), 0)
        # 记账快照：unload_plugin_tools 会清空该插件的覆盖记录，须先读
        had_overrides = bool(_CROSS_ROOT_OVERRIDES.get(plugin_name))
        previous = [reg for reg in self._registry.list() if reg.source == f"plugin:{plugin_name}"]
        unload_plugin_tools(plugin_name, tool_names, self._registry, root_tracker=self._root_tracker)
        cleanup.callback(_dispose, previous, self._registry.list())
        CapabilityRegistry.get_instance().release_plugin(plugin_name, surface="tool", cleanup=cleanup)
        self._loaded.pop(plugin_name, None)
        # 摘除该插件的工具模块引用：_load_module 常驻 sys.modules，
        # 不清理则旧模块对象（含模块级单例/依赖）在进程内滞留，
        # 卸载后旧代码仍可能被引用、重装时命中旧缓存。
        _purge_tool_modules(plugin_name)
        # 跨根覆盖恢复：仅当该插件确实覆盖过低等级根工具时才需重扫
        if had_overrides:
            self._restore_lower_roots(removed_rank)
        else:
            logger.debug(f"[PluginToolLoader] {plugin_name} 未覆盖低等级根工具，跳过跨根恢复重扫")

    def reload_plugin(self, plugin_name: str, *, incremental=False) -> bool:
        """仅试载目标目录。在临时表完成全部注册后，一次发布；失败保留旧版本。"""
        if not plugin_name or Path(plugin_name).name != plugin_name or plugin_name in (".", ".."):
            return False
        if (
            not _is_plugin_enabled(plugin_name)
            or not _is_component_enabled(plugin_name)
            or _is_plugin_load_blocked(plugin_name)
        ):
            self.unload_plugin(plugin_name)
            return True
        with ExitStack() as cleanup, self._scan_lock:
            return self._reload_locked(plugin_name, cleanup, incremental=incremental)

    def _reload_locked(self, plugin_name: str, cleanup: ExitStack, *, incremental=False) -> bool:
        from drifox_zero.capabilities.registry import CapabilityRegistry

        # 清理动作可能再调用宿主，必须在退出扫描锁后执行。
        caps = CapabilityRegistry.get_instance()
        with caps.stage_reload(plugin_name, cleanup, surface="tool") as publish_scope:
            registry = self._registry
            source = f"plugin:{plugin_name}"
            before = registry.snapshot()
            owned = {name for name, reg in before.items() if reg.source == source}
            old_modules = _owned_modules(plugin_name)
            old_overrides = _CROSS_ROOT_OVERRIDES.get(plugin_name, set())
            rank = _roots_service.ROOT_KIND_PRIORITY.get(_roots_service.root_kind(self._root_of_plugin(plugin_name)), 0)
            roots = dict(self._root_tracker)
            overrides = {}
            staged = ToolRegistry()
            staged._tools = {name: reg for name, reg in before.items() if name not in owned}
            names = set()
            modules = {}
            try:
                with registry.stage_filter(plugin_name) as filters:
                    trial = _ToolTrial(plugin_name, self._roots, self._recent)
                    from ._independent_tools import EntryIndex

                    scope = caps.scope_for(plugin_name, "tool")
                    index = EntryIndex.begin(trial.selected, trial.entries, scope)
                    prior = self._entry_indices.get(plugin_name)
                    reusable = {}
                    kept = {}
                    if incremental and index and prior is None and not old_overrides:
                        prior = index.startup_index(before, owned)
                    if incremental and index and prior and index.helpers == prior.helpers and not old_overrides:
                        reusable = prior.reusable(trial, old_modules, before, owned, _tool_item_gate())
                        trial.check_origin()
                    for root, path in trial.entries:
                        text = None
                        if index is not None and prior is not None and path in reusable:
                            from drifox_zero.loaders._source_file import read_entry_text

                            digest, module, records = reusable[path]
                            text = read_entry_text(path)
                            if hashlib.sha256(text.encode()).digest() == digest:
                                if names.intersection(records):
                                    raise ValueError("独立入口不能重复注册同名工具")
                                trial.digests[path] = digest
                                if trial.recent is not None and trial.compiled is not None:
                                    cached = trial.recent.lookup(path, text)
                                    if cached is not None:
                                        trial.compiled.remember(path, text, cached)
                                key = module.__name__
                                kept[key] = modules[key] = module
                                staged._tools.update({name: before[name] for name in records})
                                names.update(records)
                                index.entries[path] = prior.entries[path]
                                continue
                        module = _load_module(
                            plugin_name,
                            path,
                            root_kind=_roots_service.root_kind(root),
                            strict=True,
                            trial=trial,
                            source=text,
                        )
                        if module is None:
                            continue
                        modules[module.__name__] = module
                        proxy = _PluginRegistryProxy(staged, plugin_name, root=root, root_tracker=roots)
                        proxy.overrides = overrides
                        proxy.binding = vars(module).get("__drifox_entry_binding__")
                        contribute("tools", scope, module.register, proxy.register)
                        if sys.modules.get(module.__name__) is not module:
                            raise ImportError(f"工具入口在注册期间被替换或卸载: {path.name}")
                        if proxy.rejected:
                            raise ValueError(f"工具登记校验失败: {path.name}")
                        if index is not None:
                            if names.intersection(proxy.registered_names):
                                raise ValueError("独立入口不能重复注册同名工具")
                            if proxy.registered_names and proxy.attempted == len(proxy.registered_names):
                                index.record(path, trial.digests[path], module, proxy.registered_names, staged)
                        names.update(proxy.registered_names)
                    # 同一轮先完成全部注册。自检仍使用候选作用域，不能在复核之后改写入口。
                    for key, module in modules.items():
                        if key not in kept:
                            check_health(module)
                trial.verify(names)
                if index and (old_overrides or not index.complete(trial, filters, overrides)):
                    index = None
                if kept and index is None:
                    self._entry_indices.pop(plugin_name, None)
                    raise RuntimeError("入口不再独立，请整包重载")
                if any(sys.modules.get(key) is not module for key, module in modules.items()):
                    raise ImportError("工具模块在试载期间被替换")
                incoming = {name: staged.get(name) for name in names}
                # 延后监听器通知，确保观察者看到新工具及对应的资源，且可安全重入扫描。
                cleanup.enter_context(registry.notify_batch())
                with publish_scope():
                    previous = registry.replace_plugin_tools(plugin_name, before, incoming, filters.get(plugin_name))
                    for module in kept.values():
                        vars(module)["__drifox_tool_scope__"] = ref(scope)
            except Exception as exc:
                _purge_tool_modules(plugin_name)
                _restore_modules(plugin_name, old_modules)
                cleanup.callback(_dispose, [reg for reg in staged.list() if reg.source == source], before.values())
                logger.warning(
                    "[PluginToolLoader] 插件 {} 重载失败，保留旧注册（last-known-good）: {}", plugin_name, exc
                )
                return False

            if index is None:
                self._entry_indices.pop(plugin_name, None)
            else:
                self._entry_indices[plugin_name] = index
            if kept:
                previous = {name: entry for name, entry in previous.items() if incoming.get(name) is not entry}
            self._recent = trial.compiled
            _forget_modules(plugin_name, {key: old_modules[key] for key in old_modules.keys() - modules.keys()})
            for key in owned - names:
                self._root_tracker.pop(key, None)
            self._root_tracker.update({name: roots[name] for name in names})
            self._loaded.pop(plugin_name, None)
            if names:
                self._loaded[plugin_name] = names
            covered = (old_overrides & names) | overrides.get(plugin_name, set())
            if covered:
                _CROSS_ROOT_OVERRIDES[plugin_name] = covered
            else:
                _CROSS_ROOT_OVERRIDES.pop(plugin_name, None)
            if old_overrides - names:
                self._restore_lower_roots(rank)
            from drifox_zero import turns

            def uses_previous(snapshot):
                return any(snapshot._tools.get(name) is entry for name, entry in previous.items())

            # 旧插件默认仍由 Python 回收，只有明确声明私有全局量随版本结束的入口提前释放。
            disposable = tuple(
                (key, module)
                for key, module in old_modules.items()
                if key not in kept
                and type(module) is ModuleType
                and vars(module).get("__drifox_release_globals__") is True
            )
            cleanup.callback(
                turns.retire_when_unused,
                registry,
                uses_previous,
                _retire_tools,
                previous.values(),
                registry.list(),
                disposable,
            )
            return True

    def on_tools_reloaded(self, listener: Callable[[], None]) -> None:
        """注册热重载完成监听（后台线程回调；仅 watcher 轮询检测到变更时触发）"""
        self._reload_listeners.append(listener)

    def _notify_reloaded(self) -> None:
        """通知全部监听者：一次轮询周期内的重扫已完成"""
        for listener in list(self._reload_listeners):
            try:
                listener()
            except Exception as e:
                logger.warning(f"[PluginToolWatcher] 热重载监听回调失败: {e}")

    def _signature(self) -> Tuple:
        """目录变更指纹：(path, mtime, size) 列表（多根聚合）"""
        sig = []
        for root in self._roots:
            for plugin_name, py in _iter_tool_modules(Path(root)):
                try:
                    st = py.stat()
                    sig.append((str(py), st.st_mtime_ns, st.st_size))
                except OSError:
                    pass
        return tuple(sig)


# ========== 进程级惰性单例 ==========

_plugin_watcher: Optional[PluginToolWatcher] = None
_plugin_watcher_lock = threading.Lock()


def ensure_plugin_tool_watcher() -> Optional[PluginToolWatcher]:
    """获取进程级 watcher 单例（惰性构造，幂等）。

    watcher 自身无线程/轮询语义（scan_now 由 watchfiles 主链驱动：
    builtin_reloaders._reload_tools），本函数仅负责单例构造。
    """
    global _plugin_watcher
    if _plugin_watcher is not None and _plugin_watcher._registry is ToolRegistry.get_instance():
        return _plugin_watcher
    with _plugin_watcher_lock:
        registry = ToolRegistry.get_instance()
        if _plugin_watcher is not None and _plugin_watcher._registry is registry:
            return _plugin_watcher
        try:
            _plugin_watcher = PluginToolWatcher(registry=registry)
            logger.debug("[PluginToolWatcher] watcher 单例已创建（事件驱动，无线程）")
        except Exception as e:
            logger.warning(f"[PluginToolWatcher] watcher 创建失败: {e}")
            return None
    return _plugin_watcher
