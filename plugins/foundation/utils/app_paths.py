# -*- coding: utf-8 -*-
"""应用数据目录解析（纯路径模块，零重依赖）。

从 plugins.foundation.utils.utils 拆出的动机：utils 顶层 import Settings → Qt →
AppKit(pyobjc)，core.store 等无 GUI 场景 import 该链路会被动拉起 AppKit
（实测 import 期 RSS +134MB）。本模块只允许 os/sys/pathlib 级依赖，
AppKit 延迟 import 保留在函数体内（仅打包环境调用时触发）。
禁止在本模块新增任何 UI/配置层 import。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path


def get_app_data_dir() -> Path:
    """获取应用数据目录（跨平台兼容）
    开发环境: 当前目录/.drifox
    PyInstaller打包: ~/.drifox（用户 home 目录，可写）
    macOS .app: ~/Library/Application Support/Drifox/.drifox
    测试/多实例隔离: 设置环境变量 DRIFOX_DATA_DIR 后一律使用该目录
    （优先级最高，置于 frozen 判断之前，UI 驱动库与测试脚手架依赖此隔离）。
    """
    env_dir = os.environ.get("DRIFOX_DATA_DIR")
    if env_dir:
        path = Path(env_dir)
        # 热路径只查询已存在的目录，避免每次调用都尝试创建并处理 FileExistsError。
        if not path.is_dir():
            path.mkdir(parents=True, exist_ok=True)
        return path
    # 开发环境
    if not hasattr(sys, "_MEIPASS") and not getattr(sys, "frozen", False):
        return Path(".drifox")
    return installed_data_dir()


def installed_data_dir() -> Path:
    """安装版用户目录。开发版仅在共享同一登录的本机凭据时使用。"""
    # macOS .app: 使用 Application Support（用户可写）
    if sys.platform == "darwin":
        if not hasattr(sys, "_MEIPASS") and not getattr(sys, "frozen", False):
            return Path.home() / "Library" / "Application Support" / "Drifox" / ".drifox"
        from AppKit import NSApplicationSupportDirectory, NSFileManager, NSUserDomainMask

        paths = NSFileManager.defaultManager().URLsForDirectory_inDomains_(
            NSApplicationSupportDirectory, NSUserDomainMask
        )
        if paths:
            app_support_path = paths[0].fileSystemRepresentation().decode("utf-8")
            app_support = Path(app_support_path) / "Drifox"
            app_support.mkdir(parents=True, exist_ok=True)
            return app_support / ".drifox"
    # Windows/Linux 打包: 使用 ~/.drifox（用户 home，不受安装位置限制）
    return Path.home() / ".drifox"


def get_default_workspaces_dir(override: str = "") -> Path:
    """未指定项目根目录时的默认工作区根目录。

    override 来自「设置 → 通用 → 默认项目目录」（空 = 内置默认）。
    - DRIFOX_DATA_DIR 优先：测试/多实例隔离始终用自己的数据目录；
    - override 指向的目录不存在时回退内置默认（不在这里建目录，也不信
      另一台机器同步过来的盘符）；
    - 本函数只解析，不创建目录，创建由调用方（_ensure_temp_workdir）负责。
    """
    root = os.environ.get("DRIFOX_DATA_DIR")
    if root:
        return Path(root).resolve() / "workspaces"
    candidate = (override or "").strip()
    if candidate:
        try:
            path = Path(os.path.expanduser(candidate)).absolute()
            if path.is_dir():
                return path
        except (OSError, ValueError):
            pass
    return Path.home() / ".drifox" / "workspaces"


def normalize_workspace_paths(paths: list[str]) -> list[str]:
    """按平台路径规则去重，保持用户选取顺序。"""
    unique = {}
    for path in paths:
        if isinstance(path, str) and path.strip():
            path = path.replace("\\", "/")
            unique.setdefault(os.path.normcase(os.path.normpath(path)), path)
    return list(unique.values())


def workspace_labels(roots):
    """同名目录按绑定顺序编号，浏览和手动输入使用同一套路径。"""
    # 名称不会在遍历中释放，同名目录从上次编号继续，同时避开原本带编号的目录。
    next_number = {}
    for root in roots:
        base = os.path.basename(os.path.normpath(root)) or os.path.splitdrive(root)[0] or "工作区"
        key = base.casefold()
        name = base
        if key in next_number:
            number = next_number[key]
            while f"{key} ({number})" in next_number:
                number += 1
            name = f"{base} ({number})"
            next_number[key] = number + 1
        next_number[name.casefold()] = 2
        yield name, root


def project_draft_v1(name: str, original: str, existing: list[str], paths: list[str],
                     initial: list[str], workspaces_only: bool) -> dict:
    """Validate a draft without probing disk or granting access to the selected paths."""
    name = name.strip()
    key = name.casefold()
    error = ""
    if name and key != original.strip().casefold() and any(key == other.strip().casefold() for other in existing):
        error = "duplicate"
    elif "\x00" in name or (not paths and (name in {".", ".."} or "/" in name or "\\" in name or os.path.splitdrive(name)[0])):
        error = "invalid_name"
    changed = not workspaces_only or (bool(paths) and paths != initial)
    return {"version": 1, "name": name, "error": error, "can_submit": bool(name and not error and changed)}
