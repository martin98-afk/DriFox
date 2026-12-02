# -*- coding: utf-8 -*-
"""
系统工具插件 — 共享路径工具（自包含）

供工具预览将绝对路径转为相对路径。
"""
import os


def to_rel_path(path: str) -> str:
    """将绝对路径转为相对项目根目录的路径（便于预览展示）"""
    if not path or not os.path.isabs(path):
        return path
    base = os.getcwd()
    try:
        # normpath 统一分隔符后再比较
        if os.path.normpath(path).startswith(os.path.normpath(str(base))):
            rel = os.path.relpath(path, base)
            return rel.replace("\\", "/")
    except (ValueError, OSError):
        pass
    return path
