# -*- coding: utf-8 -*-
"""unified diff → 预览页差异模型（纯 stdlib，无 Qt 依赖）

输入是工具（edit / multi_edit）结果里随带的 unified diff 文本，输出两样东西：
1. ``DiffModel``：可直接摆进差异视图的行序列（带新旧行号与 +/- 标记）
2. ``changed_lines()``：新文件坐标系下的变更行号集合，供源码视图跳行与标记

设计约束（与同目录其它模块一致）：
- 纯标准库，不导入 app.* 也不导入 PyQt5，逻辑可独立单测
- 行号一律 1 起；``@@ -a,b +c,d @@`` 里 b/d 缺省时按 1 处理（difflib 与 git
  都会省写长度为 1 的计数）
- 输入不是合法 unified diff（无 hunk 头 / 内容被截断）时返回空模型，调用方
  按「无差异」降级，不抛异常
"""

import re
from typing import Dict, List, Optional, Set, Tuple

# hunk 头：@@ -old_start[,old_count] +new_start[,new_count] @@ [section heading]
_HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")

# 差异视图里每行的类型
KIND_CONTEXT = " "  # 未改动（上下文）
KIND_ADD = "+"  # 新增
KIND_DEL = "-"  # 删除
KIND_HUNK = "@"  # hunk 分隔（纯视觉，不计入行号）

_DIFF_KINDS = (KIND_ADD, KIND_DEL, KIND_CONTEXT)


class DiffLine:
    """差异视图的一行

    Attributes:
        kind: ``"+"`` / ``"-"`` / ``" "`` / ``"@"``
        text: 展示文本（不含前导标记字符）
        old_no: 旧文件行号（新增行与 hunk 行为 None）
        new_no: 新文件行号（删除行与 hunk 行为 None）
    """

    __slots__ = ("kind", "text", "old_no", "new_no")

    def __init__(self, kind: str, text: str, old_no: Optional[int], new_no: Optional[int]):
        self.kind = kind
        self.text = text
        self.old_no = old_no
        self.new_no = new_no

    def __repr__(self) -> str:  # pragma: no cover - 调试用
        return f"DiffLine({self.kind!r}, old={self.old_no}, new={self.new_no}, {self.text[:24]!r})"


class DiffModel:
    """一次编辑的差异模型"""

    def __init__(self, lines: List[DiffLine], path: str = ""):
        self.lines = lines
        self.path = path

    # ── 判定 ──

    def __bool__(self) -> bool:
        return bool(self.lines)

    def __len__(self) -> int:
        return len(self.lines)

    @property
    def added(self) -> int:
        return sum(1 for ln in self.lines if ln.kind == KIND_ADD)

    @property
    def deleted(self) -> int:
        return sum(1 for ln in self.lines if ln.kind == KIND_DEL)

    # ── 派生数据 ──

    def changed_lines(self) -> Set[int]:
        """新文件坐标系下被新增或紧邻删除位置的行号（跳行与高亮用）"""
        out: Set[int] = set()
        for ln in self.lines:
            if ln.kind == KIND_ADD and ln.new_no:
                out.add(ln.new_no)
            elif ln.kind == KIND_DEL:
                # 删除行没有新文件行号：标记它「压住」的那一行（下一行的 new_no）
                out.add(_del_anchor(self.lines, ln))
        return {n for n in out if n and n > 0}

    def added_lines(self) -> Set[int]:
        return {ln.new_no for ln in self.lines if ln.kind == KIND_ADD and ln.new_no}

    def first_changed_line(self) -> int:
        """首个变更行（新文件坐标系）；无变更返回 0"""
        changed = self.changed_lines()
        return min(changed) if changed else 0

    def to_text(self) -> str:
        """还原成带标记的纯文本（供复制 / 调试）"""
        return "\n".join(f"{ln.kind}{ln.text}" for ln in self.lines)


def _del_anchor(lines: List[DiffLine], target: DiffLine) -> int:
    """删除行落点：取其后方第一行的 new_no（无则取前一行 new_no + 1）"""
    try:
        idx = lines.index(target)
    except ValueError:
        return 0
    for ln in lines[idx + 1 :]:
        if ln.new_no:
            return ln.new_no
    for ln in reversed(lines[:idx]):
        if ln.new_no:
            return ln.new_no + 1
    return 0


def parse_unified_diff(diff_text: str, path: str = "") -> DiffModel:
    """解析 unified diff 文本为 ``DiffModel``

    Args:
        diff_text: ``difflib.unified_diff`` / ``git diff`` 产出的文本
        path: 关联文件路径（仅作记录，解析不依赖它）

    Returns:
        解析出的模型；输入为空 / 无合法 hunk 时返回空模型（``bool()`` 为 False）
    """
    if not diff_text:
        return DiffModel([], path)
    out: List[DiffLine] = []
    old_no = new_no = 0
    in_hunk = False
    for raw in diff_text.splitlines():
        head = _HUNK_RE.match(raw)
        if head:
            old_no = int(head.group(1))
            new_no = int(head.group(3))
            out.append(DiffLine(KIND_HUNK, raw, None, None))
            in_hunk = True
            continue
        if not in_hunk:
            continue  # 文件头（--- / +++ / index / 提示文案）一律跳过
        if raw.startswith("\\"):
            continue  # "\ No newline at end of file"
        kind = raw[:1]
        if kind not in _DIFF_KINDS:
            # hunk 提前结束（下一个文件头 / 尾随空白）：后续内容不再属于本 hunk
            if not raw.strip():
                continue
            in_hunk = False
            continue
        text = raw[1:]
        if kind == KIND_ADD:
            out.append(DiffLine(KIND_ADD, text, None, new_no))
            new_no += 1
        elif kind == KIND_DEL:
            out.append(DiffLine(KIND_DEL, text, old_no, None))
            old_no += 1
        else:
            out.append(DiffLine(KIND_CONTEXT, text, old_no, new_no))
            old_no += 1
            new_no += 1
    # 只有 hunk 头没有任何内容行 → 不算有效差异
    if not any(ln.kind in _DIFF_KINDS for ln in out):
        return DiffModel([], path)
    return DiffModel(out, path)


def diff_for_path(diff_text: str, path: str) -> DiffModel:
    """按路径从多文件 diff 文本里取出对应段（单文件 diff 直接整体解析）

    工具结果里的 diff 通常只含一个文件；万一混入多个 ``--- a/x`` / ``+++ b/x``
    文件段，这里按 basename 命中，避免把别的文件的差异画到当前预览上。
    """
    if not diff_text:
        return DiffModel([], path)
    if not path:
        return parse_unified_diff(diff_text, path)
    want = _basename(path)
    sections = _split_sections(diff_text)
    if len(sections) <= 1:
        return parse_unified_diff(diff_text, path)
    for name, chunk in sections:
        if _basename(name) == want:
            return parse_unified_diff(chunk, path)
    return DiffModel([], path)


def _split_sections(diff_text: str) -> List[Tuple[str, str]]:
    """按 ``--- `` 文件头切段，返回 [(文件名, 段文本)]"""
    sections: List[Tuple[str, str]] = []
    name = ""
    buf: List[str] = []
    for line in diff_text.splitlines():
        if line.startswith("--- ") and not line.startswith("--- " + "\t"):
            if buf and name:
                sections.append((name, "\n".join(buf)))
            buf = []
            name = line[4:].split("\t", 1)[0].strip()
            continue
        buf.append(line)
    if buf and name:
        sections.append((name, "\n".join(buf)))
    return sections


def _basename(path: str) -> str:
    import os

    return os.path.basename(str(path).replace("\\", "/").rstrip("/"))


def changed_line_map_from_model(model: Optional[DiffModel]) -> Dict[int, str]:
    """从已解析模型派生新文件行号 → 变更类型（``"add"`` / ``"del"``）

    源码视图用它给变更行加底色；删除行记在它「压住」的那一行上（删除本身
    在新文件里已不存在）。
    """
    if model is None or not model.lines:
        return {}
    out: Dict[int, str] = {}
    for ln in model.lines:
        if ln.kind == KIND_ADD and ln.new_no:
            out[ln.new_no] = "add"
        elif ln.kind == KIND_DEL:
            anchor = _del_anchor(model.lines, ln)
            if anchor:
                out.setdefault(anchor, "del")
    return out


def changed_line_map(diff_text: str, path: str = "") -> Dict[int, str]:
    """新文件行号 → 变更类型（``"add"`` / ``"del"``），供源码视图做行底色"""
    return changed_line_map_from_model(diff_for_path(diff_text, path))
