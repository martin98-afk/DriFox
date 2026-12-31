# -*- coding: utf-8 -*-
"""契约1：plugin.json manifest schema 宽容校验。

策略（宽容优先，避免误伤）：
- 类型不符 → warning + 按缺省处理（version→"0.0.0" 等）或丢弃该字段，不拒载
- 未知字段忽略（插件可自由扩展命名空间）
- 缺 name → 回退目录名（调用方传 fallback_name）+ warning
- 校验 warning 清单由调用方存入 PluginInfo.manifest_warnings
"""

from __future__ import annotations

from pathlib import Path
from typing import Dict, List, Optional, Tuple

from drifox_zero.distribution import bundled, installed

# 字段规范表：字段名 → (期望类型元组, 缺省值或 None)
# 缺省 None 表示：类型不符时直接丢弃该字段（视为未声明，下游按缺省语义处理）
SPEC: Dict[str, tuple] = {
    "name": ((str,), None),  # 缺失回退目录名（fallback_name）
    "display_name": ((dict,), None),  # 语言码→展示名映射，可选；见 plugin_display.py
    "version": ((str,), "0.0.0"),
    "type": ((str,), None),  # 枚举值非关键，宽容
    "icon": ((str, dict), None),
    "platforms": ((list,), None),
    "min_host_version": ((str,), None),
    "api_version": ((int,), 1),
    "dependencies": ((dict,), None),
    "config_schema": ((dict,), None),
    "config_keys": ((list,), None),  # 自绘设置页的持久化键，不生成自动表单
    "module_prefixes": ((list,), None),
    "reload_paths": ((dict,), None),
    "capabilities": ((list,), None),  # 只有完全省略才适用旧插件兼容语义
}


_FIELD_TYPES = {"bool": bool, "dict": dict, "list": list, "str": str, "int": int}
_COMPONENTS = {"services"}
_ROOT_FILES = {".drifox-plugin"}
_FILE_COMPONENTS = set()
for _item in installed().values():
    _COMPONENTS.update(_item["system_services"].get("components", {}))
    _ROOT_FILES.update(_item["system_services"].get("root_files", {}))
    _FILE_COMPONENTS.update(_item["system_services"].get("root_files", {}).values())
    for _field, _type in _item["system_services"].get("manifest_fields", {}).items():
        if _field in SPEC:
            raise ValueError(f"清单字段冲突 {_field}")
        SPEC[_field] = ((_FIELD_TYPES[_type],), None)


def validate_manifest(manifest: dict, source: str = "", fallback_name: Optional[str] = None) -> Tuple[dict, List[str]]:
    """宽容校验并规范化 manifest（不改传入对象，返回副本）。

    Args:
        manifest: 已解析的清单 dict
        source: 来源标识（目录名，仅用于日志）
        fallback_name: name 缺失时的回退值（目录名）

    Returns:
        (规范化后的 manifest 副本, warning 清单)
    """
    warnings: List[str] = []
    out = dict(manifest or {})
    tag = f"[{source}] " if source else ""

    # name：缺失回退目录名 + warning
    name = out.get("name")
    if name is None or (isinstance(name, str) and not name.strip()):
        if fallback_name:
            warnings.append(f"{tag}字段 name 缺失或为空，回退目录名: {fallback_name!r}")
            out["name"] = fallback_name

    # 错写成字符串 "2" 会按兼容约定回退版本号，不能同时把空授权扩大成旧版全量授权。
    api = out.get("api_version")
    if api is not None and type(api) is not int and "capabilities" not in out:
        warnings.append(f"{tag}api_version 类型无效且未声明 capabilities，按空授权清单处理")
        out["capabilities"] = []
    if "capabilities" in out and not isinstance(out["capabilities"], list):
        warnings.append(f"{tag}字段 capabilities 类型应为 list，按空授权清单处理")
        out["capabilities"] = []

    for key, (types, default) in SPEC.items():
        if key == "name":
            continue  # 上方单独处理
        if key not in out or out[key] is None:
            if key not in out and default is not None:
                out[key] = default
            continue
        val = out[key]
        # bool 是 int 子类：api_version=True 这类声明按类型不符处理
        if isinstance(val, bool) and bool not in types and int in types:
            warnings.append(f"{tag}字段 {key} 类型应为 {types[0].__name__}（实际 bool），按缺省处理")
            _apply_default(out, key, default)
            continue
        if not isinstance(val, types):
            expect = "/".join(t.__name__ for t in types)
            warnings.append(f"{tag}字段 {key} 类型不符（期望 {expect}，实际 {type(val).__name__}），按缺省处理")
            _apply_default(out, key, default)
    if limits := out.get("task_limits"):
        valid = {}
        for key, value in limits.items():
            if key not in {"max_concurrency", "max_outstanding", "timeout_ms", "max_compute_bytes"}:
                warnings.append(f"{tag}未知任务限制 task_limits.{key}")
            elif type(value) is not int or value <= 0 or (key == "timeout_ms" and value > 86_400_000):
                warnings.append(f"{tag}无效任务限制 task_limits.{key}，沿用宿主默认值")
            else:
                valid[key] = value
        out["task_limits"] = valid
    if paths := out.get("reload_paths"):
        routes = {}
        for path, targets in paths.items():
            segments = path.lower().split("/") if isinstance(path, str) else [""]
            if (
                any(s in ("", ".", "..") or "\\" in s or ":" in s or "*" in s for s in segments)
                # 根文件型组件只保留配置文件名，同名目录可以存放服务实现。
                or (segments[0] in _COMPONENTS and segments[0] not in _FILE_COMPONENTS)
                or segments[0] in _ROOT_FILES
                or not isinstance(targets, list)
                or not targets
                or not all(isinstance(t, str) and t in _COMPONENTS for t in targets)
            ):
                warnings.append(f"{tag}忽略无效的共享源码重载规则 {path!r}")
                continue
            routes["/".join(segments)] = list(dict.fromkeys(targets))
        out["reload_paths"] = routes
    return out, warnings


def _apply_default(out: dict, key: str, default) -> None:
    if default is not None:
        out[key] = default
    else:
        out.pop(key, None)


# 清单目录查找顺序：与 PluginManager._scan_one_plugin_dir 保持一致
_MANIFEST_DIRS = (
    ".drifox-plugin",
    *(
        folder
        for info in bundled().values()
        for folder, component in info["system_services"].get("root_files", {}).items()
        if component == "__manifest__" and folder not in (".", "..") and Path(folder).name == folder
    ),
)


def _manifest_data(plugin_dir, *, strict=False) -> dict:
    """宿主入口必须区分无清单的老插件和存在但无法核实的清单。"""
    import json

    from drifox_zero.loaders._source_file import read_manifest_bytes

    base = Path(plugin_dir)
    for sub in _MANIFEST_DIRS:
        path = base / sub / "plugin.json"
        try:
            try:
                path.lstat()
            except FileNotFoundError:
                continue
            data = json.loads(read_manifest_bytes(path).decode("utf-8"))
            if not isinstance(data, dict):
                raise ValueError("清单必须是对象")
            return data
        except Exception as exc:
            if strict:
                raise PermissionError(f"无法核实宿主入口清单 {path}") from exc
            return {}
    return {}


def read_manifest_data(plugin_dir) -> dict:
    """读取插件 manifest JSON 对象；缺失/读失败/非对象 → 空 dict。"""
    return _manifest_data(plugin_dir)


def host_module_prefixes(plugin_dir, selected=None):
    """仅供进程内工具、服务商和运行时组件调用。隔离插件不能附带其它宿主入口。"""
    isolated = {"service_process", "ui_process", "ui_worker"}
    if selected is not None:
        if isolated.intersection(getattr(selected, "manifest", {})):
            raise PermissionError("独立进程插件不能加载宿主组件")
        if getattr(selected, "_manifest_revision", None) is not None:
            if not selected.manifest_matches_disk():
                raise PermissionError("插件清单在装载期间改变")
            return selected.module_prefixes
    data = _manifest_data(plugin_dir, strict=True)
    if isolated.intersection(data):
        raise PermissionError("独立进程插件不能加载宿主组件")
    return selected.module_prefixes if selected is not None else _module_prefixes(data)


def read_manifest_module_prefixes(plugin_dir) -> List[str]:
    """读取插件声明的模块命名空间前缀（plugin.json → ``module_prefixes``）。

    入口检查和重载清理共用此声明，避免遗留模块或覆盖其他插件的模块。

    读取失败 / 缺字段 / 类型不符 → 返回空表（未声明即不可写，最严口径）。
    """
    return _module_prefixes(read_manifest_data(plugin_dir))


def _module_prefixes(data) -> List[str]:
    raw = data.get("module_prefixes")
    if not isinstance(raw, list):
        return []
    return [str(x) for x in raw if isinstance(x, str) and x.strip()]
