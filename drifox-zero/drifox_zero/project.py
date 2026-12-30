"""独立宿主按单个入口组合可信服务。只读取必需的同级插件，不依赖应用分发或其 CLI。"""

from __future__ import annotations

import inspect
import json
from collections.abc import Mapping
from pathlib import Path
from typing import Self

from .loaders._source_file import read_manifest_bytes


def _manifest(path: Path) -> dict:
    data = json.loads(read_manifest_bytes(path / ".drifox-plugin/plugin.json").decode("utf-8-sig"))
    if not isinstance(data, dict) or not isinstance(data.get("name"), str) or not data["name"].strip():
        raise ValueError("缺少有效的插件名")
    return data


class ServiceDependencyError(ValueError):
    """仅含静态依赖信息。可由开发命令直接呈现，不拼接插件抛出的异常。"""


def service_dependencies(plugin_dir: str | Path) -> list[Path]:
    """按加载顺序返回必需的同级服务目录。只读清单，不扫描相邻插件，不执行代码。"""
    # 允许调用者先导入项目和测试 API，再通过 configure 选择分发根。
    from .manager import PluginInfo, _uses_stdio
    from .plugin_deps import declared_of, evaluate, topo_order

    target = Path(plugin_dir).resolve(strict=True)
    plugins = {}
    pending = [(target, target.name)]
    while pending:
        path, owner = pending.pop()
        if path.name in plugins:
            continue
        if path.resolve() != path or (path / "services").is_symlink():
            raise ServiceDependencyError(f"{owner} 的依赖 {path.name} 目录不能是链接")
        try:
            manifest = _manifest(path)
        except (OSError, ValueError, RecursionError) as exc:
            raise ServiceDependencyError(f"{owner} 需要 {path.name}，请检查同级目录和插件清单") from exc
        components = manifest.get("components", {})
        if (
            manifest["name"] != path.name
            or any(key in manifest for key in ("system_services", "ui_worker", "ui_process"))
            or not isinstance(components, dict)
            or components.get("services", True) is not True
            or not (_uses_stdio(manifest) or (path / "services/__init__.py").is_file())
        ):
            raise ServiceDependencyError(f"{owner} 需要普通服务插件 {path.name}")
        info = plugins[path.name] = PluginInfo(path.name, path, manifest)
        deps = declared_of(info)
        raw = manifest.get("dependencies", {})
        requests = raw.get("plugins", {}) if isinstance(raw, dict) else None
        if not isinstance(requests, dict) or set(requests) != set(deps):
            raise ServiceDependencyError(f"{path.name} 的 dependencies.plugins 包含无效名称或版本约束")
        for dep in reversed(deps.values()):
            if not dep.optional:
                pending.append((target.parent / dep.name, path.name))
    if reasons := evaluate(plugins):
        raise ServiceDependencyError("，".join(f"{name} {reason}" for name, reason in reasons.items()))
    ordered = topo_order(plugins, {name: declared_of(info) for name, info in plugins.items()})
    return [plugins[name].path for name in ordered if name != target.name]


class ServiceProject:
    """从目标插件启动一组可信服务。每个插件保留独立作用域，退出时等待子进程回收。"""

    def __init__(
        self,
        plugin_dir: str | Path,
        *,
        runtimes: Mapping[tuple[str, str], str | Path] | None = None,
        surface: str = "default",
    ):
        from .manager import PluginManager

        self.target = Path(plugin_dir).resolve(strict=True)
        self.dependencies = tuple(service_dependencies(self.target))
        self.manager = PluginManager(self.target.parent, surface=surface, runtimes=runtimes)
        self.changed: tuple[str, ...] = ()

    async def __aenter__(self) -> Self:
        try:
            await self.reload()
        except BaseException:
            await self.manager.aclose()
            raise
        return self

    async def __aexit__(self, *exc):
        await self.manager.aclose()

    async def reload(self) -> tuple[str, ...]:
        """按内容更新已选插件，清单不能在保存时悄悄扩大允许运行的目录集合。"""
        if set(service_dependencies(self.target)) != set(self.dependencies):
            raise ServiceDependencyError("必需插件集合已变化，请核对后重新打开项目")
        names = [directory.name for directory in (*self.dependencies, self.target)]
        self.changed = await self.manager.reload_changed_async(names)
        return self.changed

    def bind(self, operation: str):
        """绑定当前代的受保护操作，适用于反复调用。换代后应重新获取。"""
        from .capabilities.catalog import service_owner

        cid = f"service.{self.target.name}:{operation}"
        if service_owner(cid) != self.target.name:
            raise ValueError("请使用目标插件的操作名")
        return self.manager.ctx[cid]

    async def call(self, operation: str, *args, **kwargs):
        """每次取当前代的操作。调用方只需要给出目标插件内的操作名。"""
        action = self.bind(operation)
        result = action(*args, **kwargs) if kwargs else action(*args)
        return await result if inspect.isawaitable(result) else result
