"""独立引擎的目录管理器。每个实例拥有自己的注册表，部署方可另外发布管理接口。"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping
from copy import deepcopy
from dataclasses import dataclass, field
from functools import cache, wraps
from pathlib import Path
from threading import Lock
from types import MappingProxyType

from .capabilities.catalog import service_owner
from .context import Context, _same_config
from .loaders._source_file import read_source
from .loaders.service_loader import _load_batch, _unload
from .plugin_deps import declared_of, evaluate, topo_order


@dataclass
class PluginInfo:
    name: str
    path: Path
    manifest: dict
    disabled_by_user: bool = False
    blocked_reason: str = ""
    revision: bytes = b""
    _manifest_digest: bytes = field(default=b"", repr=False, compare=False)
    _runtimes: Mapping[tuple[Path, str], str] | None = field(default=None, repr=False, compare=False)

    @property
    def load_blocked(self):
        return bool(self.blocked_reason)

    @property
    def version(self):
        return self.manifest.get("version", "0.0.0")

    def has_component(self, component):
        return component == "services" and self.manifest.get("components", {}).get(component, True)


# 每批最多保留 2 MiB 的清单和服务源码，提交后不跨事务复用。
_BATCH_SOURCE_LIMIT = 2 * 1024 * 1024


def _uses_stdio(manifest):
    process = manifest.get("service_process")
    return isinstance(process, dict) and "stdio" in process


def _source_revision(files):
    revision = hashlib.blake2b(digest_size=16)
    for name, digest in files:
        revision.update(name.encode())
        revision.update(digest)
    return revision.digest()


def _exclusive_update(method):
    """管理器一次只能提交一批目录状态。插件回调重入时立即失败，不能持锁等待用户代码。"""

    @wraps(method)
    def run(self, *args, **kwargs):
        if not self._updating.acquire(blocking=False):
            raise RuntimeError("插件目录正在更新，请稍后重试")
        try:
            if self.ctx.closed:
                raise RuntimeError("管理器已关闭")
            if self._directory_runtime is not None and any(
                getattr(scope, "async_directory", False) for scope in self.ctx.registry._service_scopes.values()
            ):
                raise RuntimeError("目录包含异步插件，请使用对应的异步更新方法")
            if self._directory_runtime is not None:
                self._directory_runtime.dependents = None
            return method(self, *args, **kwargs)
        finally:
            self._updating.release()

    return run


class PluginManager:
    """发现并加载 <root>/<name>/services 下的 Python 或独立服务，支持精确更新和幂等释放。"""

    def __init__(
        self,
        directory: str | Path | None = None,
        *,
        surface: str = "default",
        runtimes: Mapping[tuple[str, str], str | Path] | None = None,
    ):
        """runtimes 按 (插件名, 运行时标识) 授权本实例。传入时不继承进程环境中的授权。"""
        self.directory = Path(directory).resolve() if directory is not None else None
        self._runtimes = None
        if runtimes is not None:
            if self.directory is None:
                raise ValueError("指定运行时需要插件根目录")
            grants = {}
            for (name, runtime), executable in runtimes.items():
                if not name or service_owner(f"service.{name}:check") != name:
                    raise ValueError("运行时授权需要有效的插件名")
                grants[self.directory / name, runtime] = str(executable)
            self._runtimes = MappingProxyType(grants)
        self.ctx = Context(surface=surface)
        self._updating = Lock()
        self._directory_runtime = None
        self._plugins: dict[str, PluginInfo] = {}
        self._disabled = set()
        self._order: dict[str, int] = {}
        self._initialized = False
        self.ctx.on_dispose(self._shutdown)

    def get_plugin(self, name):
        return self._plugins.get(name)

    def is_initialized(self):
        return self._initialized

    def is_component_enabled(self, name, component):
        plugin = self._plugins.get(name)
        return bool(
            plugin and plugin.has_component(component) and not plugin.disabled_by_user and not plugin.load_blocked
        )

    def iter_load_order(self):
        deps = {name: declared_of(info) for name, info in self._plugins.items()}
        for name in topo_order(self._plugins, deps):
            yield self._plugins[name]

    def _read(self, name: str, *, capture=None, remaining=_BATCH_SOURCE_LIMIT):
        if self.ctx.closed:
            raise RuntimeError("管理器已关闭")
        if self.directory is None:
            raise RuntimeError("未指定插件目录")
        if not name or service_owner(f"service.{name}:check") != name:
            raise ValueError(f"非法插件名 {name}")
        path = self.directory / name
        snapshot = None
        if capture is not None:
            from .loaders._single_entry import FlatSnapshot

            snapshot = FlatSnapshot.capture(path, remaining)
        if snapshot is None:
            manifest = path / ".drifox-plugin/plugin.json"
            if not path.is_dir() or not manifest.is_file():
                return None
            if path.is_symlink() or not manifest.resolve().is_relative_to(path) or (path / "services").is_symlink():
                raise ValueError(f"插件路径超出指定目录 {name}")
            raw = read_source(manifest, 256 * 1024 + 1)
        else:
            raw = snapshot.raw
        if len(raw) > 256 * 1024:
            raise ValueError(f"服务清单太大 {name}")
        info = json.loads(raw)
        # 独立服务入口在制作快照时复核。保存期间短暂缺失不能误判为卸载。
        if snapshot is None and not (isinstance(info, dict) and _uses_stdio(info)):
            if not (path / "services/__init__.py").is_file():
                return None
        if not isinstance(info, dict) or info.get("name") != name or "system_services" in info:
            raise ValueError(f"无效的普通插件清单 {name}")
        if "ui_process" in info or "ui_worker" in info:
            # 独立引擎没有 Qt 宿主，也不能因附带 services 目录在本进程执行 UI 插件。
            return None
        caps, components = info.get("capabilities", []), info.get("components", {})
        if not isinstance(caps, list) or not all(isinstance(item, str) and item.strip() for item in caps):
            raise ValueError(f"能力声明格式有误 {name}")
        if not isinstance(components, dict) or not isinstance(components.get("services", True), bool):
            raise ValueError(f"组件声明格式有误 {name}")

        # 同秒等长保存也需要重载。独立服务同时追踪原生扩展和随包数据。
        def sources():
            if "frontend" in info:
                from .frontend import Frontend

                view = Frontend(path, info["frontend"])
                for key, digest in view.digests.items():
                    yield "frontend/" + key, digest
            if "service_process" in info:
                from .loaders.process_service import snapshot_files

                settings = info["service_process"]
                private = _uses_stdio(info) or (isinstance(settings, dict) and settings.get("sandbox") == "wasi")
                files = snapshot_files(path, private=private)
            elif snapshot is not None and capture is not None:
                capture[name] = snapshot
                if snapshot.children:
                    revisions = {file: digest for file, (_, digest) in snapshot.children.items()}
                    revisions[snapshot.entry] = snapshot.digest
                    for file in sorted(revisions):
                        yield "services/" + file.name, revisions[file]
                else:
                    yield "services/__init__.py", snapshot.digest
                return
            else:
                files = ((file, read_source(file)) for file in self._service_files(path))
            for file, data in files:
                yield file.relative_to(path).as_posix(), hashlib.blake2b(data, digest_size=16).digest()

        return PluginInfo(
            name,
            path,
            info,
            disabled_by_user=name in self._disabled,
            revision=_source_revision(sources()),
            _manifest_digest=hashlib.blake2b(raw, digest_size=16).digest(),
            _runtimes=self._runtimes,
        )

    @staticmethod
    def _service_files(path):
        services = path / "services"
        for file in sorted(services.rglob("*.py")):
            if file.is_symlink() or not file.resolve().is_relative_to(services):
                raise ValueError(f"服务源码不在插件目录内 {file}")
            yield file

    def _accept_config(self, info: PluginInfo) -> bool:
        old = self._plugins.get(info.name)
        if old is None or info.revision != old.revision or "config" not in info.manifest:
            return False
        scope = self.ctx.registry._service_scopes.get(info.name)
        if scope is None or scope.closed or getattr(scope, "async_directory", False):
            return False
        ref = getattr(scope, "config_fork", None)
        fork = ref() if ref is not None else None
        if fork is None or fork.status != "active":
            return False
        # 改权限、依赖、入口或任何其它清单字段时必须重新试载。
        if not _same_config({**old.manifest, "config": info.manifest["config"]}, info.manifest):
            return False
        accepted = fork._update(deepcopy(info.manifest["config"]), restart=False, baseline=old.manifest["config"])
        if scope.closed or fork.status == "disposed":
            raise RuntimeError("配置更新期间插件已卸载")
        return accepted

    def _plan(self, plugins, changed):
        if self.ctx.closed:
            raise RuntimeError("管理器已关闭")
        reasons = evaluate(plugins, disabled=self._disabled)
        reg = self.ctx.registry
        enabled = {
            name
            for name, info in plugins.items()
            if name not in reasons and not info.disabled_by_user and info.has_component("services")
        }
        active = set(reg._service_scopes)
        order = topo_order(plugins, {name: declared_of(info) for name, info in plugins.items()})
        stage = [plugins[name] for name in order if name in enabled and (name in changed or name not in active)]
        removed = active - enabled
        return reasons, order, stage, removed

    def _sync(self, plugins, changed, *, accept_config=False, snapshots=None):
        reasons, order, stage, removed = self._plan(plugins, changed)
        reg = self.ctx.registry
        if accept_config and len(stage) == len(changed) == 1 and not removed and self._accept_config(stage[0]):
            stage = []
        if stage or removed:
            _load_batch(reg, stage, standalone=True, remove=removed, owner=self.ctx, snapshots=snapshots)
        self._install(plugins, order, reasons)

    def _install(self, plugins, order, reasons):
        if self.ctx.closed:
            raise RuntimeError("管理器已关闭")
        self._order = {name: i for i, name in enumerate(order)}
        self._plugins = plugins
        for name, info in plugins.items():
            info.blocked_reason = reasons.get(name, "")
        self._initialized = True

    def _changed(self, info: PluginInfo) -> bool:
        old = self._plugins.get(info.name)
        return (
            old is None
            or info.revision != old.revision
            or info.disabled_by_user != old.disabled_by_user
            or not _same_config(info.manifest, old.manifest)
        )

    @_exclusive_update
    def reload_changed(self, names: Iterable[str]) -> tuple[str, ...]:
        """按监听器提供的目录名定向核对。整批通过后才切换，返回内容发生变化的插件名。"""
        if isinstance(names, str):
            names = (names,)
        updates = {}
        snapshots = {}
        for name, info in self._read_batch(dict.fromkeys(names), snapshots):
            if info is None:
                if name in self._plugins:
                    updates[name] = None
            elif self._changed(info):
                updates[name] = info
        if not updates:
            return ()
        # 只改服务源码时，清单、依赖顺序和禁用状态没有改变。保持已拦截的插件不激活。
        if all(
            info is not None
            and (old := self._plugins.get(name)) is not None
            and info.disabled_by_user == old.disabled_by_user
            and _same_config(info.manifest, old.manifest)
            for name, info in updates.items()
        ):
            active = self.ctx.registry._service_scopes
            stage = [updates[name] for name in sorted(updates, key=self._order.__getitem__) if name in active]
            if stage:
                _load_batch(self.ctx.registry, stage, standalone=True, owner=self.ctx, snapshots=snapshots)
                if self.ctx.closed:
                    raise RuntimeError("管理器已关闭")
            for name, info in updates.items():
                self._plugins[name].revision = info.revision
        else:
            plugins = self._plugins.copy()
            for name, info in updates.items():
                if info is None:
                    plugins.pop(name, None)
                else:
                    plugins[name] = info
            self._sync(plugins, updates, accept_config=True, snapshots=snapshots)
        return tuple(updates)

    def _read_batch(self, names, snapshots):
        """发现和试载共享已检查的平面包。大包和嵌套包仍独立读取，发布前均要复核。"""
        remaining = _BATCH_SOURCE_LIMIT
        for name in names:
            if not isinstance(name, str):
                raise TypeError("插件名必须为字符串")
            info = self._read(name, capture=snapshots if remaining > 0 else None, remaining=remaining)
            if snapshot := snapshots.get(name):
                remaining -= snapshot.size
            yield name, info

    def _scan(self, snapshots=None):
        if self.directory is None:
            raise RuntimeError("未指定插件目录")
        if snapshots is None:
            snapshots = {}
        names = {path.parent.name for path in self.directory.glob("*/services")}
        # 已发布的跨语言服务即使整个组件目录被替换，也要先复核清单。
        names.update(name for name, info in self._plugins.items() if _uses_stdio(info.manifest))
        return {name: info for name, info in self._read_batch(sorted(names), snapshots) if info is not None}

    @_exclusive_update
    def start(self):
        """首次发现及加载，后续调用仅更新代码、清单或依赖发生变化的插件。"""
        snapshots = {}
        plugins = self._scan(snapshots)
        changed = {name for name, info in plugins.items() if self._changed(info)}
        self._sync(plugins, changed, accept_config=True, snapshots=snapshots)
        return self.ctx

    @_exclusive_update
    def reload(self, name: str):
        return self._reload(name)

    def _reload(self, name: str):
        snapshots = {}
        info = self._read(name, capture=snapshots)
        old = self._plugins.get(name)
        # 强制刷新仍要重新执行入口。仅当已运行的插件清单和禁用状态完全一致时复用依赖顺序。
        if (
            info is not None
            and old is not None
            and name in self.ctx.registry._service_scopes
            and not old.load_blocked
            and not old.disabled_by_user
            and not info.disabled_by_user
            and info._manifest_digest == old._manifest_digest
            and _same_config(info.manifest, old.manifest)
        ):
            _load_batch(self.ctx.registry, [info], standalone=True, owner=self.ctx, snapshots=snapshots)
            if self.ctx.closed:
                raise RuntimeError("管理器已关闭")
            self._plugins[name] = info
            return info
        plugins = self._plugins.copy()
        if info is not None:
            plugins[name] = info
        else:
            plugins.pop(name, None)
        self._sync(plugins, [name], snapshots=snapshots)
        return info

    @_exclusive_update
    def unload(self, name: str):
        self._disabled.add(name)
        plugins = self._plugins.copy()
        plugins.pop(name, None)
        self._sync(plugins, [])

    @_exclusive_update
    def enable(self, name: str):
        disabled = name in self._disabled
        self._disabled.discard(name)
        try:
            return self._reload(name)
        except BaseException:
            if disabled:
                self._disabled.add(name)
            raise

    def _async_directory(self):
        from .loaders.async_directory import Directory

        if self._directory_runtime is None:
            self._directory_runtime = Directory(self)
        return self._directory_runtime

    async def start_async(self) -> Context:
        """在当前事件循环内发现并批量加载同步及异步目录插件。"""
        return await self._async_directory().update("start")

    async def reload_changed_async(self, names: Iterable[str]) -> tuple[str, ...]:
        return await self._async_directory().update("changes", (names,) if isinstance(names, str) else tuple(names))

    async def reload_async(self, name: str):
        return await self._async_directory().update("reload", (name,))

    async def unload_async(self, name: str):
        await self._async_directory().update("unload", (name,))

    async def enable_async(self, name: str):
        return await self._async_directory().update("enable", (name,))

    async def settle(self):
        """等待外部服务变化引起的重新绑定及清理。"""
        if self._directory_runtime is not None:
            await self._directory_runtime.settle()

    async def aclose(self):
        if self._directory_runtime is not None:
            self._directory_runtime.check_waiter()
        try:
            await self.ctx.adispose()
        finally:
            await self.settle()

    def _shutdown(self):
        # start() 交出的根上下文与管理器共用生命周期，任一入口关闭均释放动态模块。
        if self._directory_runtime is not None:
            self._directory_runtime.stop()
        for name in reversed(tuple(self.ctx.registry._service_scopes)):
            _unload(self.ctx.registry, name)
        self._order.clear()
        self._plugins.clear()
        self._initialized = False

    def close(self):
        self.ctx.dispose()


@cache
def _standalone():
    return PluginManager()


def get_manager():
    """仅供使用进程默认注册表的加载器查询。"""
    import sys

    from .application import _require_engine, extension

    _require_engine(sys._getframe(1))
    provider = extension("manager")
    return provider() if provider else _standalone()
