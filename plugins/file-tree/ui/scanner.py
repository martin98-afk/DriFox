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


def _read_directory(directory: str) -> List[_DirEntry]:
    """只为可见条目排序，目录在前，同组按小写名称稳定排序。"""
    if not os.path.isdir(directory):
        return []
    dirs: List[_DirEntry] = []
    files: List[_DirEntry] = []
    with os.scandir(directory) as it:
        for entry in it:
            # 与原排序键一致，跟随目录软链接，类型查询失败交给调用方处理。
            is_dir = entry.is_dir()
            name = entry.name
            if not _should_show(name, is_dir):
                continue
            try:
                item = _DirEntry(name, entry.path, is_dir)
            except OSError:
                continue
            (dirs if is_dir else files).append(item)
    dirs.sort(key=lambda e: e.name.lower())
    files.sort(key=lambda e: e.name.lower())
    dirs.extend(files)
    return dirs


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
            self.finished.emit(_read_directory(self._directory))
        except Exception as e:
            self.error.emit(f"{e}\n{traceback.format_exc()}")


# ── 树筛选：单目录扫描 / 整树文件名索引 ────────────────────


def scan_directory(directory: str) -> List[_DirEntry]:
    """同步扫描单个目录（与 _TreeScanner 同过滤/排序规则）；只给命中链 populate 用"""
    if not directory:
        return []
    try:
        return _read_directory(directory)
    except OSError:
        return []


def _collect_ancestors(path: str, root_norm: str, dirs: set) -> None:
    """把 path 的所有祖先目录（不含 root 自身）加入 dirs"""
    root_key = os.path.normcase(root_norm)
    cur = os.path.dirname(os.path.normpath(path))
    while cur:
        # 当前目录已有命中时，往上的祖先链也已收齐。
        if cur in dirs or os.path.normcase(cur) == root_key:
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
    另存目录路径引用，供命中项按树的显示顺序导航。
    """
    items: List[tuple] = []
    folders: set[str] = set()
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
                path = os.path.join(dirpath, d)
                items.append((d.lower(), path))
                folders.add(path)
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
    return {"items": items, "folders": folders, "root": root_norm, "truncated": truncated}


class NameQuery:
    """即时结果和磁盘索引共用规则。路径限定父目录，单个词只匹配名称。"""

    def __init__(self, root: str, text: str):
        root = os.path.normpath(root) if root else ""
        prefix = root.replace("\\", "/").rstrip("/") + "/"
        self.offset = len(prefix) if root else 0
        query = text.strip().replace("\\", "/").lower()
        self.anchored = query.startswith(("./", prefix.lower()))
        if query.startswith(prefix.lower()):
            query = query[len(prefix) :]
        query = query.removeprefix("./").strip("/")
        self.text = query
        self.parent, _, self.leaf = query.rpartition("/")
        self.terms = self.leaf.split()
        self.simple = not self.anchored and not self.parent and len(self.terms) == 1

    def matches(self, name: str, path: str) -> bool:
        """name 已转小写。空格分词时至少一个词命中名称，避免整棵子树被选入。"""
        if self.simple:
            return self.leaf in name
        if not self.terms:
            return False
        if self.anchored or self.parent:
            if not name.startswith(self.leaf):
                return False
            parent = path[self.offset :].rpartition(os.sep)[0].replace(os.sep, "/").lower()
            return parent == self.parent or (not self.anchored and parent.endswith("/" + self.parent))
        relative = path[self.offset :].lower()
        for term in self.terms:
            if term not in relative:
                return False
        return any(term in name for term in self.terms)


def match_name_index(index: dict, needle: str, *, max_matches: int = 2000) -> dict:
    """只读内存。匹配名称和路径，收集命中项的所有祖先。"""
    root = index.get("root") or ""
    query = NameQuery(root, needle)
    matches: list[str] = []
    dirs: set[str] = set()
    truncated = bool(index.get("truncated"))
    if query.text:
        items = index.get("items") or ()
        if query.simple:
            term = query.leaf
            found = (path for name, path in items if term in name)
        elif query.parent or query.anchored:
            term = query.leaf
            found = (path for name, path in items if name.startswith(term) and query.matches(name, path))
        else:
            found = (path for name, path in items if query.matches(name, path))
        for path in found:
            matches.append(path)
            _collect_ancestors(path, root, dirs)
            if len(matches) >= max_matches:
                truncated = True
                break
    return {"matches": matches, "dirs": sorted(dirs), "truncated": truncated}
