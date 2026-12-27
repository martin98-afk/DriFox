"""分发目录中系统服务插件的轻量索引。"""

from __future__ import annotations

import json
import os
import stat
from functools import lru_cache
from pathlib import Path

from .loaders._source_file import read_source

_root: Path | None = None
_mode: str | None = None


def configure(directory: str | Path, *, mode: str | None = None) -> None:
    """在首次装配前选择分发根与入口。未选择入口时保留完整目录供开发工具读取。"""
    global _root, _mode
    path = Path(directory).resolve(strict=True)
    # PyInstaller 在 macOS 将 Python 数据文件放在 Resources，Frameworks 中只保留链接。
    # 源码快照、预编译文件名、监听与提交复核都需要同一个物理路径。
    if path.name == "Frameworks" and path.parent.name == "Contents":
        resources = path.parent / "Resources"
        if (path / "plugins").resolve() == resources / "plugins":
            path = resources
    if path == _root and (mode is None or mode == _mode):
        return
    if (_root is not None and _root != path) or _mode is not None or installed.cache_info().currsize:
        raise RuntimeError("必须在首次装配插件之前选择分发根与入口")
    _root, _mode = path, mode


def root() -> Path:
    if _root is None:
        raise RuntimeError("没有配置分发根")
    return _root


def trusted_path(directory: Path) -> bool:
    """只有分发根下的原始目录有资格发布宿主级接口，清单 type 或同名副本不能提权。"""
    base = root() / "plugins"
    try:
        if not directory.name.isidentifier() or directory.name.startswith("_"):
            return False
        if os.name == "posix":
            # 只解析一次允许链接的分发根。每个下级节点都要当场核对类型，不能缓存授权。
            if directory.parent != base and directory.parent != base.resolve(strict=True):
                return False
            return (
                stat.S_ISDIR(directory.lstat().st_mode)
                and stat.S_ISDIR((directory / "services").lstat().st_mode)
                and stat.S_ISREG((directory / "services/__init__.py").lstat().st_mode)
                and stat.S_ISDIR((directory / ".drifox-plugin").lstat().st_mode)
                and stat.S_ISREG((directory / ".drifox-plugin/plugin.json").lstat().st_mode)
            )
        actual = directory.resolve(strict=True)
        return (
            actual == base.resolve() / directory.name
            and not directory.is_symlink()
            and (directory / "services/__init__.py").resolve(strict=True) == actual / "services/__init__.py"
            and (directory / ".drifox-plugin/plugin.json").resolve(strict=True) == actual / ".drifox-plugin/plugin.json"
        )
    except OSError, RuntimeError:
        return False


def read_system(directory: Path) -> dict:
    if not trusted_path(directory):
        raise PermissionError(f"系统服务插件路径不可信 {directory}")
    path = directory / ".drifox-plugin/plugin.json"
    raw = read_source(path, 256 * 1024 + 1)
    if len(raw) > 256 * 1024:
        raise ValueError(f"服务清单太大 {path}")
    manifest = json.loads(raw)
    if not isinstance(manifest, dict) or manifest.get("name") != directory.name:
        raise ValueError(f"服务插件目录与清单名称不一致 {directory}")
    if not isinstance(manifest.get("system_services"), dict):
        raise ValueError(f"缺少系统服务声明 {path}")
    modes = manifest["system_services"].get("modes")
    if modes is not None and (not isinstance(modes, list) or not all(isinstance(m, str) and m for m in modes)):
        raise ValueError(f"系统服务入口声明无效 {path}")
    return manifest


@lru_cache(maxsize=1)
def installed() -> dict[str, dict]:
    """只读带系统服务入口的随包插件。普通插件的发现与门禁仍由 PluginManager 负责。"""
    result = {}
    if _root is None:
        return result
    base = root() / "plugins"
    for entry in sorted(base.glob("*/services/__init__.py")):
        path = entry.parent.parent
        # read_system 在读取前统一验证目录和入口。PermissionError 同样落入下面的跳过分支。
        try:
            result[path.name] = read_system(path)
        except ValueError, OSError:
            continue
    return result


@lru_cache(maxsize=1)
def bundled() -> dict[str, dict]:
    """按服务提供者声明的启动入口选装。未选中的服务不会执行入口或发布能力。"""
    if _mode is None:
        return installed()
    return {
        name: info
        for name, info in installed().items()
        if _mode in info["system_services"].get("modes", [_mode])
    }


@lru_cache(maxsize=1)
def inactive_services() -> frozenset[str]:
    return frozenset(installed().keys() - bundled().keys())


@lru_cache(maxsize=2)
def _role_index(section: str) -> dict[str, tuple[tuple[str, str], ...]]:
    """只索引启动时选定的清单，按原顺序保留同名实现。启停、授权和实例仍在调用时解析。"""
    roles: dict[str, list[tuple[str, str]]] = {}
    for provider, info in bundled().items():
        for role, action in info["system_services"].get(section, {}).items():
            roles.setdefault(role, []).append((provider, f"service.{provider}:{action}"))
    return {role: tuple(entries) for role, entries in roles.items()}


def implementations(role: str):
    """以声明的契约名定位随包实现。实现所在的插件仍拥有对应的服务。"""
    yield from _role_index("implements").get(role, ())


def extension_bindings(role: str) -> tuple[tuple[str, str], ...]:
    return _role_index("extensions").get(role, ())


def runtime_contracts(name: str, manifest: dict) -> frozenset[str]:
    """只为运行时依赖展开契约，当前清单可以收窄启动时已获准的范围。"""
    original = bundled().get(name, {}).get("system_services", {})
    requested = manifest.get("system_services", {}).get("uses", [])
    if not isinstance(requested, list):
        return frozenset()
    return frozenset(cid for role in original.get("uses", ()) if role in requested for _, cid in implementations(role))


@lru_cache(maxsize=1)
def surfaces() -> dict[str, dict]:
    declared = {"default": {}, "runtime": {}}
    for owner, info in bundled().items():
        for key, options in info["system_services"].get("surfaces", {}).items():
            if key in declared:
                raise ValueError(f"{owner} 重复声明入口 {key}")
            declared[key] = options
    return declared


def primary_surface() -> str:
    return next((key for key, options in surfaces().items() if options.get("primary")), "default")
