# -*- coding: utf-8 -*-
"""目录扫描 — 异步扫描 + 过滤规则 + 数据结构

设计约束（闭包）：
- 不导入 plugins.conversation_engine.core 或 plugins.qt_frontend.widgets 内部的任何模块
- 所有文件操作直接通过 stdlib 完成
"""

import os
import traceback
from typing import List, Optional, Set

from PyQt5.QtCore import QObject, pyqtSignal


# ── 过滤规则 ──────────────────────────────────────────────

_HIDDEN_DIRS: Set[str] = {
    ".git",
    "__pycache__",
    "node_modules",
    ".venv",
    ".env",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    ".hypothesis",
    ".playwright-mcp",
}

_HIDDEN_FILES: Set[str] = {
    ".DS_Store",
    "Thumbs.db",
}


def _should_show(name: str, is_dir: bool) -> bool:
    """智能过滤：判断文件/目录是否应该显示"""
    if is_dir:
        return name not in _HIDDEN_DIRS
    if name in _HIDDEN_FILES:
        return False
    if name.startswith("."):
        return False
    return True


# ── 目录条目数据结构 ────────────────────────────────────


class _DirEntry:
    """目录条目数据结构"""

    __slots__ = ("name", "path", "is_dir", "children")

    def __init__(self, name: str, path: str, is_dir: bool):
        self.name = name
        self.path = path
        self.is_dir = is_dir
        self.children: Optional[List["_DirEntry"]] = None

    def __repr__(self):
        return f"<{('DIR' if self.is_dir else 'FILE')} {self.name}>"


# ── 异步目录扫描工作器 ─────────────────────────────────


class _TreeScanner(QObject):
    """后台线程目录扫描器

    ★ 目录在构造时绑定、``scan()`` 无参：``QThread.started`` 只能连接到
    bound method（receiver=scanner，亲和 worker 线程）才能让扫描真正落在
    worker 线程执行。此前 connect 到 lambda（无 receiver）会被 PyQt queued
    回主线程，扫描全程占用主线程（卡 UI 元凶之一）。
    """

    finished = pyqtSignal(object)  # List[_DirEntry]
    error = pyqtSignal(str)

    def __init__(self, directory: str):
        super().__init__()
        self._directory = directory

    def scan(self):
        """扫描构造时绑定的目录（在工作线程中调用）"""
        try:
            directory = self._directory
            entries: List[_DirEntry] = []
            if not os.path.isdir(directory):
                self.finished.emit(entries)
                return

            with os.scandir(directory) as it:
                for entry in sorted(it, key=lambda e: (not e.is_dir(), e.name.lower())):
                    try:
                        name = entry.name
                        is_dir = entry.is_dir()
                        if not _should_show(name, is_dir):
                            continue
                        entries.append(_DirEntry(name=name, path=entry.path, is_dir=is_dir))
                    except OSError:
                        continue

            self.finished.emit(entries)
        except Exception as e:
            self.error.emit(f"{e}\n{traceback.format_exc()}")


# ── 树筛选：单目录扫描 / 整树文件名索引 ────────────────────


def scan_directory(directory: str) -> List[_DirEntry]:
    """同步扫描单个目录（与 _TreeScanner 同过滤/排序规则）；只给命中链 populate 用"""
    entries: List[_DirEntry] = []
    if not directory or not os.path.isdir(directory):
        return entries
    try:
        with os.scandir(directory) as it:
            for entry in sorted(it, key=lambda e: (not e.is_dir(), e.name.lower())):
                try:
                    name = entry.name
                    is_dir = entry.is_dir()
                    if not _should_show(name, is_dir):
                        continue
                    entries.append(_DirEntry(name=name, path=entry.path, is_dir=is_dir))
                except OSError:
                    continue
    except OSError:
        pass
    return entries


def _collect_ancestors(path: str, root_norm: str, dirs: set) -> None:
    """把 path 的所有祖先目录（不含 root 自身）加入 dirs"""
    root_key = os.path.normcase(root_norm)
    cur = os.path.dirname(os.path.normpath(path))
    while cur:
        if os.path.normcase(cur) == root_key:
            break
        parent = os.path.dirname(cur)
        if parent == cur:
            break  # 到文件系统顶层，防死循环
        dirs.add(cur)
        cur = parent


def build_name_index(root: str, *, max_entries: int = 200000, is_cancelled=None) -> dict:
    """一次整树扫描建立文件名索引（后台线程调用；跨输入复用）

    os.walk 不跟随目录符号链接、用 _should_show 剪枝隐藏目录；只存
    ``(小写文件名, 完整路径)`` 轻量元组，不建树对象（大仓库内存可控）。
    返回 ``{"items": [...], "root": normpath(root), "truncated": bool}``。
    """
    items: List[tuple] = []
    truncated = False
    root_norm = os.path.normpath(root) if root else ""
    if not root_norm or not os.path.isdir(root_norm):
        return {"items": items, "root": root_norm, "truncated": False}
    try:
        for dirpath, dirnames, filenames in os.walk(root_norm, onerror=lambda _e: None):
            if is_cancelled and is_cancelled():
                return {}
            dirnames[:] = [d for d in dirnames if _should_show(d, True)]
            for d in dirnames:
                if len(items) >= max_entries:
                    truncated = True
                    break
                items.append((d.lower(), os.path.join(dirpath, d)))
            if truncated:
                break
            for f in filenames:
                if not _should_show(f, False):
                    continue
                if len(items) >= max_entries:
                    truncated = True
                    break
                items.append((f.lower(), os.path.join(dirpath, f)))
            if truncated:
                break
    except OSError:
        pass
    return {"items": items, "root": root_norm, "truncated": truncated}


def match_name_index(index: dict, needle: str, *, max_matches: int = 2000) -> dict:
    """在已建索引里做文件名子串匹配（纯内存，不碰磁盘）

    返回 ``{"matches": [...], "dirs": [...], "truncated": bool}``；命中超过
    max_matches 提前截断（继续输入缩窄即可）。
    """
    needle_l = (needle or "").strip().lower()
    result = {"matches": [], "dirs": [], "truncated": bool(index.get("truncated"))}
    if not needle_l:
        return result
    root_norm = index.get("root") or ""
    matches: List[str] = []
    dirs: set = set()
    for name_l, path in index.get("items") or ():
        if needle_l in name_l:
            matches.append(path)
            _collect_ancestors(path, root_norm, dirs)
            if len(matches) >= max_matches:
                result["truncated"] = True
                break
    result["matches"] = matches
    result["dirs"] = sorted(dirs)
    return result
