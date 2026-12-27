# -*- coding: utf-8 -*-
"""工具参数流式进度。编辑工具统计已收到的操作行数，执行后由文件 diff 接管。"""

import re
from typing import Dict, Tuple

_PATH_KEY_PATTERN = re.compile(r'"(?:path|file_path|file|target)"\s*:\s*"([^"]*)')
_EDIT_FIELDS = {
    "oldString": "del",
    "old_string": "del",
    "oldstring": "del",
    "newString": "add",
    "new_string": "add",
    "newstring": "add",
    "text": "add",
}
_LINE_FIELDS = {"write": {"content": "add"}, "edit": _EDIT_FIELDS, "multi_edit": _EDIT_FIELDS}


def _range_size(item: dict) -> int:
    """替换和删除使用闭区间，省略 end_line 表示单行。插入不占用原行。"""
    first = item.get("start_line")
    last = item.get("end_line", first)
    if type(first) is int and type(last) is int and 0 < first <= last:
        return last - first + 1
    return 0


def estimate_parsed_lines(tool_name: str, args: dict) -> tuple[int, int]:
    """实参到达时延续运行框统计，避免重新序列化整段正文。"""
    fields = _LINE_FIELDS.get(tool_name)
    if not fields:
        return 0, 0
    add = deleted = 0
    items = (args.get("edits") or args.get("corrections")) if tool_name != "write" else None
    for item in items if isinstance(items, list) else [args]:
        if not isinstance(item, dict):
            continue
        if tool_name != "write":
            deleted += _range_size(item)
        for key, value in item.items():
            kind = fields.get(key)
            if not kind or not isinstance(value, str):
                continue
            if kind == "del":
                deleted += len(value.splitlines())
            elif key != "text" or item.get("action") != "delete":
                add += len(value.splitlines())
    return add, deleted


# 字符串内按普通文本段和完整转义读取。半个转义留到下次，不把孤立反斜杠算成新行。
_STRING_PART = re.compile(r'[^"\\]+|\\u[0-9a-fA-F]{4}|\\[^u]|"')
_ESCAPES = {"n": "\n", "r": "\r", "f": "\f"}
_NUMBER = re.compile(r"-?[0-9]+")


class StreamingLineCounter:
    """每个 tool_call 独立消费新增参数，不保存正文，也不反复扫描前缀。

    只提取根对象和 edits/corrections 数组内的操作。完整 JSON 的校验仍由接收器负责。
    """

    def __init__(self, tool_name: str):
        self._fields = _LINE_FIELDS.get(tool_name, {})
        self._depth = 0
        self._in_edits = False
        self._in_string = False
        self._key: str | None = None
        self._pending = ""
        self._scalar = ""
        self._tail = ""
        self._range: dict[str, int] = {}
        self._add = self._deleted = self._text = 0
        self._delete_action = False

    @staticmethod
    def supports(tool_name: str) -> bool:
        return tool_name in _LINE_FIELDS

    @property
    def complete(self) -> bool:
        return self._depth == 0 and not self._in_string

    @property
    def lines(self) -> tuple[int, int]:
        added = self._add + (0 if self._delete_action else self._text)
        return added, self._deleted + _range_size(self._range)

    def _string_part(self, part: str) -> None:
        key = self._key
        if key is None or key == "action":
            self._scalar = (self._scalar + part)[:32]
            return
        kind = self._fields.get(key)
        if not kind or not (self._depth == 1 or (self._in_edits and self._depth == 3)):
            return
        # 带上上一段的末字符，抵消跨块半行，同时合并切开的 CRLF。
        extra = len((self._tail + part).splitlines()) - bool(self._tail)
        self._tail = part[-1]
        if kind == "del":
            self._deleted += extra
        elif key == "text":
            self._text += extra
        else:
            self._add += extra

    def _read_string(self, data: str, i: int) -> int:
        """消费一个完整文本段、转义或结束引号，返回下一个读取位置。"""
        match = _STRING_PART.match(data, i)
        if not match:
            # 合法的未完转义最长为反斜杠、u 和三个十六进制数字。
            self._pending = data[i : i + 5]
            return len(data)
        part = match[0]
        if part == '"':
            self._in_string = False
            if self._key is None:
                self._key = self._scalar
            elif self._key == "action":
                self._delete_action = self._scalar == "delete"
        else:
            if part.startswith("\\"):
                part = chr(int(part[2:], 16)) if part[1] == "u" else _ESCAPES.get(part[1], part[1])
            self._string_part(part)
        return match.end()

    def feed(self, delta: str) -> None:
        if not self._fields:
            return
        data = self._pending + delta
        self._pending = ""
        i = 0
        while i < len(data):
            if self._in_string:
                i = self._read_string(data, i)
                continue

            ch = data[i]
            if ch == '"':
                self._in_string = True
                self._tail = self._scalar = ""
            elif ch in "{[":
                if self._depth == 1:
                    self._in_edits = ch == "[" and self._key in ("edits", "corrections") and "text" in self._fields
                self._depth += 1
                self._key = None
            elif ch in "}]":
                if self._in_edits and self._depth == 3:
                    self._add, self._deleted = self.lines
                    self._range.clear()
                    self._text = 0
                    self._delete_action = False
                self._depth -= 1
                if self._depth == 1:
                    self._in_edits = False
            elif ch == ",":
                self._key = None
            elif self._in_edits and self._depth == 3 and self._key in ("start_line", "end_line"):
                number = _NUMBER.match(data, i)
                if number:
                    # 等分隔符到达再认定行号，避免把 118 暂读成 1，虚增删除范围。
                    if number.end() == len(data):
                        self._pending = number[0][:20]
                        break
                    if len(number[0]) <= 18:
                        self._range[self._key] = int(number[0])
                    i = number.end()
                    continue
            i += 1


def estimate_streaming_lines(tool_name: str, buffer_text: str) -> Tuple[int, int]:
    """一次性估算半截 JSON 的操作行数，流式接收器复用同一计数器。"""
    counter = StreamingLineCounter(tool_name)
    counter.feed(buffer_text)
    return counter.lines


def count_escaped_newlines(fragment: str) -> int:
    """统计片段里的换行转义数：连续反斜杠个数为**奇数**时才是 `\\n` 转义"""
    count = 0
    i = 0
    n = len(fragment)
    while i < n:
        if fragment[i] != "\\":
            i += 1
            continue
        j = i
        while j < n and fragment[j] == "\\":
            j += 1
        run = j - i
        if j < n and fragment[j] == "n" and run % 2 == 1:
            count += 1
            i = j + 1
            continue
        i = j
    return count


def extract_partial_path(buffer_text: str) -> str:
    """从半截 JSON 缓冲里提取文件路径（**容忍未闭合字符串**，返回已接收部分）。

    原正则要求引号闭合（`"([^"]+)"`），而写文件时 JSON 长时间不闭合
    → 运行框长时间只能显示「写入文件中」而没有文件名。改成吃到已接收字符为止，
    路径可随流式逐渐变长。
    """
    if not buffer_text:
        return ""
    m = _PATH_KEY_PATTERN.search(buffer_text)
    return m.group(1) if m else ""


# 进度推送节流：字符增长门槛与时间间隔（原 200/500 字符门槛让运行框长时间不动）
PROGRESS_MIN_CHARS = 40
PROGRESS_MIN_INTERVAL_MS = 150
PROGRESS_MAX_INTERVAL_MS = 400

# 兼容使用旧版步长重算的 SDK 调用方，内置接收器按增量统计。
LINE_ESTIMATE_STEP = 2000


def should_emit_progress(
    prev_len: int,
    args_len: int,
    last_ts_ms: float,
    now_ms: float,
    min_chars: int = PROGRESS_MIN_CHARS,
    min_interval_ms: int = PROGRESS_MIN_INTERVAL_MS,
    max_interval_ms: int = PROGRESS_MAX_INTERVAL_MS,
) -> bool:
    """是否推送一次工具参数进度（兼顾界面动效与 IPC 频率）。

    - 首帧（prev_len=0）恒发；
    - 字符增长达门槛**且**距上次 ≥ min_interval_ms：发（防高频 IPC）；
    - 距上次 ≥ max_interval_ms：保底发（即使字符没怎么涨，也让界面持续有反馈）。
    """
    if not prev_len:
        return True
    elapsed = now_ms - last_ts_ms
    if elapsed >= max_interval_ms:
        return True
    return (args_len - prev_len) >= min_chars and elapsed >= min_interval_ms


def build_progress_payload(
    tool_name: str,
    buffer_text: str,
    args_len: int,
    path: str = "",
    prev_lines: Tuple[int, int] = (0, 0),
    reuse_lines: bool = False,
) -> Tuple[Dict[str, object], Tuple[int, int]]:
    """构造 progress 事件参数，并返回本次行数估计（供调用方保存以实现「只增不减」）。

    Args:
        reuse_lines: True 时直接采用 prev_lines。内置接收器传入当前增量计数，避免重复扫描。

    Returns:
        (payload, (add, dele)) —— payload 至少含 `_status` / `_args_len`；
        编辑类工具行数非零时追加 `_add_lines` / `_del_lines`；`path` 非空时追加 `_path`。
    """
    payload: Dict[str, object] = {"_status": "loading", "_args_len": args_len}
    if path:
        payload["_path"] = path
    if reuse_lines:
        add, dele = int(prev_lines[0]), int(prev_lines[1])
    else:
        add, dele = estimate_streaming_lines(tool_name, buffer_text)
        # 只增不减：流式期间参数只增，已计出的值不回退（防正则失配导致数字抖动）
        add = max(add, int(prev_lines[0]))
        dele = max(dele, int(prev_lines[1]))
    if add or dele:
        payload["_add_lines"] = add
        payload["_del_lines"] = dele
    return payload, (add, dele)
