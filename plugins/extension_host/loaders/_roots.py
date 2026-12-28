# -*- coding: utf-8 -*-
"""loaders 共享的插件根定位与加载门禁工具。

plugin_tool_loader / provider_loader / runtime_component_loader 三处原本
各自维护逐字同构的 _ROOT_KIND_* 常量与 _plugin_roots/_root_kind，收敛于此。
系统根取自当前扩展宿主插件所在的插件目录。
"""

from __future__ import annotations

from pathlib import Path
from typing import Dict, List, Optional

from loguru import logger

from ..dependencies import safe_mode

# 插件根等级：system < user。低等级根注册的同名工具可被高等级根覆盖
_ROOT_KIND_SYSTEM = "system"  # 项目工作树 plugins/（含 plugins/system/）
_ROOT_KIND_USER = "user"  # 用户数据目录 <app_data>/plugins/
_ROOT_KIND_PRIORITY: Dict[str, int] = {_ROOT_KIND_SYSTEM: 0, _ROOT_KIND_USER: 1}


def plugin_roots() -> List[Path]:
    """插件扫描根（公开 API，等价 ``_plugin_roots()``）。

    插件用它定位自己的安装目录、遍历其他插件、写跨插件工具时需要。

    返回顺序：[系统根(项目工作树 plugins/), 用户根(<app_data>/plugins/)]。
    安全模式下只返回系统根（与扫描行为一致）。

    Returns:
        List[Path]：已存在的根目录列表（绝对路径；不存在的根被过滤）。
    """
    out: List[Path] = []
    for p in _plugin_roots():
        try:
            if p.exists():
                out.append(p.resolve())
        except OSError:
            continue
    return out


def _plugin_roots() -> List[Path]:
    """插件扫描根：项目 plugins/（含 system）+ 用户插件目录

    安全模式只返回系统根：工具/服务商/运行时组件三个 loader 共用本函数，
    返回用户根就会在系统插件之外继续 import 用户插件代码。
    """
    roots = [Path(__file__).resolve().parents[2]]
    if safe_mode.is_safe_mode():
        return roots
    try:
        from ..dependencies import base_paths

        roots.append(base_paths.get_app_data_dir() / "plugins")
    except Exception:
        pass
    return roots


def _root_kind(root: Optional[Path]) -> str:
    """识别 root 等级：项目工作树 → system；app_data/plugins → user

    测试场景传入自定义 root（既非工作树也非 app_data），按 system 兜底。
    """
    if root is None:
        return _ROOT_KIND_SYSTEM
    try:
        from ..dependencies import base_paths

        user_root = base_paths.get_app_data_dir() / "plugins"
        if root == user_root:
            return _ROOT_KIND_USER
    except Exception:
        pass
    return _ROOT_KIND_SYSTEM


def _is_selected_plugin_dir(directory: Path) -> bool:
    """同名插件已有发现结果时，仅加载生效副本；独立运行的 loader 仍可发现新插件。"""
    from ..managers.plugin_manager import PluginManager

    pm = PluginManager.get_instance()
    selected = pm.get_plugin(directory.name) if pm.is_initialized() else None
    return selected is None or selected.path == directory or selected.path.resolve() == directory.resolve()


def _ordered_plugin_dirs(plugin_root: Path) -> List[Path]:
    """列出插件根下的子目录，按前置依赖拓扑序排列。

    无依赖声明时与 ``sorted(plugin_root.iterdir())`` 逐项一致（现状零变化）。
    PluginManager 未初始化 / 查询失败 → 退回字典序（loader 可独立运行）。
    """
    try:
        entries = list(plugin_root.iterdir())
    except OSError:
        return []
    try:
        from ..managers.plugin_manager import PluginManager

        pm = PluginManager.get_instance()
        if not pm.is_initialized():
            return sorted(entries)
        rank = {p.name: i for i, p in enumerate(pm.iter_load_order())}
    except Exception as e:
        # 拓扑序不可用时静默退回字典序会让加载顺序无痕改变，留一条 debug 便于定位
        logger.debug(f"[Loaders] 拓扑序不可用，退回字典序: {e}")
        return sorted(entries)
    if not rank:
        return sorted(entries)
    # 有拓扑序时按排名和原文件名一次排好，避免先对全部 Path 做一遍无效排序。
    return sorted(entries, key=lambda d: (rank.get(d.name, len(rank)), d.name))


def _is_plugin_load_blocked(plugin_name: str, *, log_tag: str) -> bool:
    """P1/P2：检查插件是否被版本/平台门禁拦截（load_blocked）。

    仅在 PluginManager 已初始化且能查到插件时检查；否则视为不拦截（放行）。

    log_tag：各 loader 自带的日志前缀（如 [ProviderLoader]），失败放行日志
    沿用调用方前缀，便于定位来源。
    """
    try:
        from ..managers.plugin_manager import PluginManager

        pm = PluginManager.get_instance()
        if not pm.is_initialized():
            return False
        plugin = pm.get_plugin(plugin_name)
        if plugin is None:
            return False
        # 三类宿主入口共用此门禁。切换为独立进程时也要撤销先前进程内的注册。
        manifest = getattr(plugin, "manifest", None)
        if isinstance(manifest, dict) and {"service_process", "ui_worker", "ui_process"}.intersection(manifest):
            return True
        return bool(getattr(plugin, "load_blocked", False))
    except Exception as e:
        logger.warning(f"{log_tag} 门禁检查失败，默认放行 {plugin_name}: {e}")
        return False
