# -*- coding: utf-8 -*-
"""工具参数流式进度。预览只比较已收到的变更，执行后由文件 diff 接管。"""

import difflib
import io
import json
import operator
import re
from itertools import islice, takewhile
from typing import Dict, Tuple

_PATH_KEY_PATTERN = re.compile(r'"(?:path|file_path|file|target)"\s*:\s*"([^"]*)')
_EDIT_FIELDS = {
    "oldString": "oldString",
    "old_string": "oldString",
    "oldstring": "oldString",
    "oldText": "oldString",
    "newString": "newString",
    "new_string": "newString",
    "newstring": "newString",
    "newText": "newString",
    "text": "text",
}
_LINE_FIELDS = {"write": {"content": "text"}, "edit": _EDIT_FIELDS, "multi_edit": _EDIT_FIELDS}
_ENDINGS = tuple("\n\r\v\f\x1c\x1d\x1e\x85\u2028\u2029")


def _range_size(item: dict) -> int:
    """替换和删除使用闭区间，省略 end_line 表示单行。插入不占用原行。"""
    if item.get("action") in ("insert_before", "insert_after"):
        return 0
    first = item.get("start_line", item.get("line"))
    last = item.get("end_line", first)
    if type(first) is int and type(last) is int and 0 < first <= last:
        return last - first + 1
    return 0


def _changed_lines(before: list[str], text: str, partial: bool) -> tuple[int, int]:
    """对齐上下文。新串未闭合时，未收到的原文尾部还不能判为删除。"""
    return _row_diff(before, text.splitlines(), text, partial)


def _row_diff(before: list[str], after: list[str], text: str, partial: bool) -> tuple[int, int]:
    if not before:
        return len(after), 0
    # 长文件大多只改中间数行。先跳过相同前缀，避免重复行触发全表匹配。
    start = sum(takewhile(bool, map(operator.eq, before, after)))
    if start == min(len(before), len(after)):
        return len(after) - start, 0 if partial else len(before) - start
    stop = len(after)
    if partial and not text.endswith(_ENDINGS):
        # 半行可能是下一行上下文。前缀相同的部分不应在每个词元上闪现 +1。
        last = after[-1]
        if last not in before and (
            (stop <= len(before) and before[stop - 1].startswith(last)) or any(line.startswith(last) for line in before)
        ):
            stop -= 1
            if stop == start:
                return 0, 0
    # 覆盖写入常在同一位置恢复原文。末尾连续三行已对齐时跳过尚未输入的原文。
    aligned = partial and start + 3 <= stop <= len(before) and before[stop - 3 : stop] == after[stop - 3 : stop]
    end = stop if aligned else len(before)
    # 不复制共同的前后缀。半截文本只在已经重新对齐时才允许倒着匹配。
    suffix = 0
    if not partial or aligned:
        left = islice(reversed(before), len(before) - end, len(before) - start)
        right = islice(reversed(after), len(after) - stop, len(after) - start)
        suffix = sum(takewhile(bool, map(operator.eq, left, right)))
    old, new = before[start : end - suffix], after[start : stop - suffix]
    matches = difflib.SequenceMatcher(None, old, new).get_matching_blocks()
    same = sum(block.size for block in matches)
    # 最后一块是哨兵。只有已经对齐的下一段上下文，才能确认它之前的缺行。
    confirmed = len(old)
    if partial and not suffix:
        confirmed = matches[-2].a + matches[-2].size if len(matches) > 1 else 0
    return len(new) - same, confirmed - same


def _item_lines(item: dict, pending: str = "", before: list[str] | None = None) -> tuple[int, int]:
    if "oldString" in item:
        if pending == "oldString" or "newString" not in item:
            return 0, 0
        return _changed_lines(item["oldString"].splitlines(), item["newString"], pending == "newString")
    if item.get("action") == "delete":
        return 0, _range_size(item)
    text = item.get("text", item.get("newString"))
    if before is not None:
        return _changed_lines(before, text, bool(pending)) if text is not None else (0, 0)
    # 没有原文快照时，行号编辑仍可按闭区间估算。短串只收到 new 时先等 old。
    size = _range_size(item)
    return len(text.splitlines()) if text and ("text" in item or size) else 0, size


def estimate_parsed_lines(tool_name: str, args: dict) -> tuple[int, int]:
    """完整参数与增量共用同一套逐项差异计算，别名只计一次。"""
    fields = _LINE_FIELDS.get(tool_name)
    if not fields:
        return 0, 0
    add = deleted = 0
    items = (args.get("edits") or args.get("corrections")) if tool_name != "write" else None
    for item in items if isinstance(items, list) else [args]:
        if not isinstance(item, dict):
            continue
        normalized = {k: item[k] for k in ("action", "start_line", "end_line", "line") if k in item}
        normalized.update({fields[k]: v for k, v in item.items() if k in fields and isinstance(v, str)})
        plus, minus = _item_lines(normalized)
        add += plus
        deleted += minus
    return add, deleted


# 字符串内按普通文本段和完整转义读取。半个转义留到下次，不把孤立反斜杠算成新行。
_STRING_PART = re.compile(r'[^"\\]+|\\u[0-9a-fA-F]{4}|\\[^u]|"')
_ESCAPES = {"n": "\n", "r": "\r", "f": "\f", "b": "\b", "t": "\t"}
_NUMBER = re.compile(r"-?[0-9]+")
_SURROGATE = re.compile(r"[\ud800-\udfff]")


class _ProgressRows:
    """只在正在接收的一个字符串内复用完整行。末行可能跨包补字或补 LF。"""

    def __init__(self):
        self._old: list[str] | None = None
        self._rows: list[str] = []
        self._offset = 0

    def compare(self, before: list[str] | str, text: str) -> tuple[int, int]:
        if isinstance(before, str):
            # 同一 newString 内，先前已解析的 oldString 不会变化。
            if self._old is None:
                self._old = before.splitlines()
            before = self._old

        rows = self._rows
        tail = text[self._offset :].splitlines()
        if not tail:
            return _row_diff(before, rows, text, True)
        for line in islice(tail, len(tail) - 1):
            index = len(rows)
            # 长文件覆盖写入通常只改了几行。相同行直接引用快照中的原字符串。
            rows.append(before[index] if index < len(before) and line == before[index] else line)
        # splitlines 已去掉换行符。末行连同分隔符一起重读，以便识别跨包 CRLF。
        ending = 2 if text.endswith("\r\n") else int(text.endswith(_ENDINGS))
        self._offset = len(text) - len(tail[-1]) - ending
        rows.append(tail[-1])
        try:
            return _row_diff(before, rows, text, True)
        finally:
            rows.pop()


class StreamingLineCounter:
    """每个调用只解析新增片段。有快照时在推送帧合并批量编辑，普通写入仅增量计数。"""

    def __init__(self, tool_name: str, preview=None):
        self._fields = _LINE_FIELDS.get(tool_name, {})
        self._preview = preview
        self._depth = 0
        self._in_edits = False
        self._in_string = False
        self._key: str | None = None
        self._pending = ""
        self._field = ""
        self._value = io.StringIO()
        self._file = {}
        self._item = {}
        self._edits: list[dict] = []
        self._combined: tuple[int, int] | None = None
        self._add = self._deleted = 0
        self._tail = ""
        self._written = 0
        self._progress: _ProgressRows | None = None
        self._prefix = ""
        self._has_surrogates = False

    @staticmethod
    def supports(tool_name: str) -> bool:
        return tool_name in _LINE_FIELDS

    @property
    def complete(self) -> bool:
        return self._depth == 0 and not self._in_string

    def snapshot_lines(self, parsed: dict | None, raw_args: str = "") -> tuple[int, int] | None:
        """用已有参数比较快照，长 JSON 只在流结束时解析一次。失败时保留逐项估算。"""
        if self._preview is None:
            return None
        try:
            return self._preview.stats(parsed if parsed is not None else json.loads(raw_args))
        except Exception:
            return None

    def _original(self, item: dict) -> list[str] | None:
        if self._preview is None:
            return None
        try:
            return self._preview.original(self._file, item)
        except Exception:
            # 预览器热卸载、引用失效等均不影响模型流和工具执行。
            self._preview = None
            return None

    def _settle(self) -> None:
        """数组项闭合时只更新本项。整批比较延迟到下一次进度推送。"""
        item = self._item
        if self._preview is not None:
            self._edits.append(item)
            self._combined = None
        plus, minus = _item_lines(item, before=self._original(item) if "text" in item else None)
        self._add += plus
        self._deleted += minus
        self._item = {}

    @property
    def lines(self) -> tuple[int, int]:
        if self._written:
            return self._written, 0
        pending = self._field if self._in_string and self._field in ("oldString", "newString", "text") else ""
        item = self._item
        if pending and pending != "oldString":
            item = {**item, pending: self._string_value()}
        if "line" in item and "action" not in item:
            # 插入常先给 line 再给 action，在操作类型明确之前不报删除。
            item = {k: v for k, v in item.items() if k != "line"}
        if self._preview is not None and self._fields is _EDIT_FIELDS:
            # 同一行的两次修改、行内删除和 replaceAll 都不能按项直接累加。
            old, new = item.get("oldString"), item.get("newString")
            if (
                old
                and new is not None
                and (not pending or (pending == "newString" and "\n" not in old and not old.startswith(new)))
            ):
                stats = self.snapshot_lines({**self._file, "edits": [*self._edits, item]})
                if stats is not None:
                    return stats
            if self._edits and self._combined is None:
                self._combined = self.snapshot_lines({**self._file, "edits": self._edits}) or (
                    self._add,
                    self._deleted,
                )
        add, deleted = self._combined or (self._add, self._deleted)
        before = self._original(item) if "text" in item or _range_size(item) else None
        # 只复用仍在追加的字段。乱序键、删除、别名覆盖和最终统计沿用逐项入口。
        if pending == "newString" and "oldString" in item:
            source = item["oldString"]
        elif pending == "text" and "oldString" not in item and item.get("action") != "delete":
            source = before
        else:
            source = None
        if source is not None:
            if self._progress is None:
                self._progress = _ProgressRows()
            plus, minus = self._progress.compare(source, item[pending])
        else:
            plus, minus = _item_lines(item, pending, before)
        return add + plus, deleted + minus

    def _start_string(self) -> None:
        self._in_string = True
        self._has_surrogates = False
        self._value = io.StringIO()
        key = self._key
        self._field = ""
        if key is None:
            self._field = "key"
        elif self._depth == 1 and key in ("path", "ref", "correction_ref"):
            self._field = key
        elif self._depth == 1 or (self._in_edits and self._depth == 3):
            self._field = key if key in ("action", "anchor") else self._fields.get(key, "")
            if key == "content" and self._field and self._original({}) is None:
                # 新文件写入无需缓存正文，保留跨块半行和 CRLF 合并所需的末字符即可。
                self._field = "write"
                self._tail = ""
                self._written = 0

    def _string_value(self) -> str:
        # 每次推送只读出新增缓冲。重复查询同一帧直接复用上次的字符串。
        if not self._value.tell():
            return self._prefix
        suffix = self._value.getvalue()
        self._value.close()
        if self._in_string:
            self._value = io.StringIO()
        if self._has_surrogates:
            # 只合并本批的代理对。未闭合字符串的末尾高代理留在缓冲区等待下一段。
            self._has_surrogates = False
            if self._in_string and 0xD800 <= ord(suffix[-1]) <= 0xDBFF:
                self._value.write(suffix[-1])
                self._has_surrogates = True
                suffix = suffix[:-1]
            suffix = suffix.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "surrogatepass")
        self._prefix += suffix
        return self._prefix

    def _read_string(self, data: str, i: int) -> int:
        """消费一个完整文本段、转义或结束引号，返回下一个读取位置。"""
        match = _STRING_PART.match(data, i)
        if not match:
            self._pending = data[i : i + 5]
            return len(data)
        part = match[0]
        field = self._field
        if part == '"':
            self._in_string = False
            self._progress = None
            if field == "key":
                self._key = self._value.getvalue()
            elif field in ("path", "ref", "correction_ref"):
                self._file[field] = self._string_value()
                self._combined = None
            elif field and field != "write":
                self._item[field] = self._string_value()
            self._prefix = ""
        elif field:
            if part.startswith("\\"):
                part = chr(int(part[2:], 16)) if part[1] == "u" else _ESCAPES.get(part[1], part[1])
            if field == "write":
                self._written += len((self._tail + part).splitlines()) - bool(self._tail)
                self._tail = part[-1]
            else:
                if not self._has_surrogates and not part.isascii() and _SURROGATE.search(part):
                    self._has_surrogates = True
                self._value.write(part)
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
                self._start_string()
            elif ch in "{[":
                if self._depth == 1:
                    self._in_edits = ch == "[" and self._key in ("edits", "corrections") and "text" in self._fields
                self._depth += 1
                self._key = None
            elif ch in "}]":
                if self._in_edits and self._depth == 3:
                    self._settle()
                    self._value = io.StringIO()
                self._depth -= 1
                if self._depth == 1:
                    self._in_edits = False
            elif ch == ",":
                self._key = None
            elif (
                ch == "t"
                and (self._depth == 1 or (self._in_edits and self._depth == 3))
                and self._key in ("replaceAll", "replace_all", "identifier")
            ):
                self._item["identifier" if self._key == "identifier" else "replaceAll"] = True
            elif self._in_edits and self._depth == 3 and self._key in ("start_line", "end_line", "line"):
                number = _NUMBER.match(data, i)
                if number:
                    # 等分隔符到达再认定行号，避免把 118 暂读成 1，虚增删除范围。
                    if number.end() == len(data):
                        self._pending = number[0][:20]
                        break
                    if len(number[0]) <= 18:
                        self._item[self._key] = int(number[0])
                    i = number.end()
                    continue
            i += 1


def estimate_streaming_lines(tool_name: str, buffer_text: str) -> Tuple[int, int]:
    """一次性估算半截 JSON 的变更行数，流式接收器复用同一计数器。"""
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
    """构造 progress 事件参数，并返回本次行数估计（同一调用的最新值）。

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
        # 新文件只增不减。替换项收到后文后可能重新对齐，不得保留过期峰值。
        if tool_name == "write":
            add = max(add, int(prev_lines[0]))
    if add or dele:
        payload["_add_lines"] = add
        payload["_del_lines"] = dele
    return payload, (add, dele)
