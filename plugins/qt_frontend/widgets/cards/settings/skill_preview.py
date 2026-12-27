"""技能详情的 Markdown 模板和配套文件清单。"""

import os
import re
from collections.abc import Iterable, Iterator
from heapq import nsmallest
from operator import attrgetter
from pathlib import Path

from ....utils.render_cache import render_cache


@render_cache(maxsize=32, max_bytes=2 * 1024 * 1024)
def skill_markup(body: str) -> str:
    """只复用相同正文的转换结果。净化和读取本地图片仍由调用方逐次执行。"""
    import markdown

    html = markdown.Markdown(extensions=["fenced_code", "nl2br", "tables"], output_format="html5").convert(body)
    return re.sub(r"<\s*style\b[^>]*>.*?<\s*/\s*style\s*>", "", html, flags=re.I | re.S)


def _visible_files(entries: Iterable[os.DirEntry[str]], dirs: list[str]) -> Iterator[os.DirEntry[str]]:
    for entry in entries:
        if entry.name.startswith("."):
            continue
        try:
            is_dir = entry.is_dir()
        except OSError:
            is_dir = False
        if not is_dir:
            yield entry
        elif entry.name != "__pycache__":
            dirs.append(entry.name)


def scan_skill_files(root: Path, limit: int = 1000) -> list[dict]:
    """保持原有先文件后子目录、各自按名称排序的深度优先顺序。"""
    files = []
    stack = [(os.fspath(root), "")]
    while stack:
        folder, prefix = stack.pop()
        if prefix and os.path.islink(folder):
            continue
        dirs = []
        try:
            with os.scandir(folder) as entries:
                # 目录可能包含大量构建产物，只保留仍能进入清单的靠前文件。
                visible = nsmallest(limit - len(files), _visible_files(entries, dirs), key=attrgetter("name"))
        except OSError:
            continue
        for entry in visible:
            try:
                # Windows 枚举结果已包含文件大小，不必按路径再查询一次。
                size = entry.stat().st_size
            except OSError:
                size = 0
            files.append({"path": prefix + entry.name, "size": size})
        if len(files) >= limit:
            break
        for name in sorted(dirs, reverse=True):
            stack.append((os.path.join(folder, name), prefix + name + "/"))
    return files
