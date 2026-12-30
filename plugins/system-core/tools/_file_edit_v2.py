"""文件操作的快照、定位、合并、事务恢复与原子提交内核。"""
from __future__ import annotations

import ast
import re
from array import array
from bisect import bisect_left, bisect_right
import codecs
import difflib
import io
import hashlib
import tokenize
from itertools import accumulate
import os
import stat
import tempfile
import threading
import uuid
from collections import OrderedDict
from typing import NamedTuple
from pathlib import Path

try:
    from compression import zstd as _codec
except ImportError:
    # 精简版 Python 可能未构建可选扩展 _zstd。
    import zlib as _codec

MAX_BYTES = 4 * 1024 * 1024
_AUTO_VERIFY_BYTES = 256 * 1024
MAX_CACHE = 24 * 1024 * 1024
MAX_PENDING = 8
_LOCKS = [threading.RLock() for _ in range(64)]
_GUARD = threading.RLock()


def lines(text: str) -> list[str]:
    return io.StringIO(text, newline="").readlines()


def decode(raw: bytes) -> str:
    if b"\0" in raw:
        raise ValueError("拒绝编辑含 NUL 的文件")
    return raw.decode("utf-8-sig")


def editable_utf8(raw: bytes) -> bool:
    """只读前几行时分段校验整个快照，避免为页外字符分配整份宽字符串。"""
    if b"\0" in raw:
        return False
    # UTF-8 的 BOM 本身也是合法字符。预览仍由 utf-8-sig 去掉文件开头的 BOM。
    decoder = codecs.getincrementaldecoder("utf-8")()
    view = memoryview(raw)
    chunk = 64 * 1024
    try:
        for start in range(0, len(raw), chunk):
            decoder.decode(view[start : start + chunk])
        decoder.decode(b"", final=True)
    except UnicodeDecodeError:
        return False
    return True


def lock(path: Path):
    return _LOCKS[hash(path.resolve()) % len(_LOCKS)]


class Snapshot(NamedTuple):
    owner: tuple
    path: Path
    raw: bytes
    visible: tuple[tuple[int, int], ...]
    full_visible: bool = False
    windows: tuple[tuple[int, int], ...] = ()  # 半开字符区间，不允许整行操作


class _Packed(NamedTuple):
    size: int
    data: bytes


_Payload = bytes | _Packed


def _pack(raw: bytes) -> _Payload:
    # 索引按完整内容比较。压缩结果与普通 bytes 分开，原文即使恰好是另一份压缩帧也不会相等。
    if len(raw) >= 64 * 1024:
        packed = _codec.compress(raw, 1)
        if len(packed) <= len(raw) * 3 // 4:
            return _Packed(len(raw), packed)
    return raw


class _Stored(NamedTuple):
    owner: tuple
    path: Path
    payload: _Payload
    visible: tuple[tuple[int, int], ...]
    full_visible: bool
    windows: tuple[tuple[int, int], ...]

    @property
    def raw(self) -> bytes:
        # 兼容旧加载器迁移快照时读取 item.raw。
        if isinstance(self.payload, bytes):
            return self.payload
        return _codec.decompress(self.payload.data)

    def snapshot(self, raw: bytes | None = None) -> Snapshot:
        return Snapshot(
            self.owner, self.path, self.raw if raw is None else raw, self.visible, self.full_visible, self.windows
        )


def _raw_size(payload: _Payload) -> int:
    return len(payload) if isinstance(payload, bytes) else payload.size


class Store:
    protocol = 9

    def __init__(self):
        self.refs: OrderedDict[str, _Stored] = OrderedDict()
        self.pending: OrderedDict[str, tuple] = OrderedDict()
        self.size = 0
        # 按压缩前的字节数和原来的引用顺序淘汰，不延长或缩短任何编辑权限。
        self._payloads: dict[_Payload, tuple[_Payload, int]] = {}
        self._fingerprints: dict[_Payload, str] = {}
        self._python_spans: OrderedDict[_Payload, tuple] = OrderedDict()
        self._hot: tuple[bytes, _Packed] | None = None

    def _key(self, raw: bytes) -> _Payload:
        # 连续分页和刚签发引用后的索引查询复用同一编码。压缩、比较均在全局锁外。
        hot = self._hot
        return hot[1] if hot is not None and hot[0] == raw else _pack(raw)

    def fingerprint(self, raw: bytes) -> str:
        payload = self._key(raw)
        with _GUARD:
            cached = self._fingerprints.get(payload)
        if cached is not None:
            return cached
        tag = hashlib.blake2s(raw, digest_size=2).hexdigest()
        with _GUARD:
            if shared := self._payloads.get(payload):
                self._fingerprints[shared[0]] = tag
        return tag

    def python_spans(self, raw: bytes):
        if not self._python_spans:
            return None
        payload = self._key(raw)
        with _GUARD:
            spans = self._python_spans.get(payload)
            if spans is not None:
                self._python_spans.move_to_end(payload)
            return spans

    def remember_python_spans(self, raw: bytes, spans):
        # 极端嵌套可能产生大量很长的限定名。只保留四份小索引。
        if len(spans) > 4096 or sum(len(name) for _, _, name in spans) > 65536:
            return
        payload = self._key(raw)
        with _GUARD:
            if shared := self._payloads.get(payload):
                self._python_spans[shared[0]] = tuple(spans)
                if len(self._python_spans) > 4:
                    self._python_spans.popitem(last=False)

    def _retain(self, key: str, item: _Stored):
        payload, count = self._payloads.get(item.payload, (item.payload, 0))
        self._payloads[payload] = payload, count + 1
        self.refs[key] = item if item.payload is payload else item._replace(payload=payload)
        self.size += (0 if count else _raw_size(payload)) + 64 * (len(item.visible) + len(item.windows))
        while self.size > MAX_CACHE or len(self.refs) > 128:
            _, old = self.refs.popitem(last=False)
            self.size -= 64 * (len(old.visible) + len(old.windows))
            payload, count = self._payloads[old.payload]
            if count == 1:
                del self._payloads[payload]
                self._fingerprints.pop(payload, None)
                self._python_spans.pop(payload, None)
                if self._hot is not None and self._hot[1] is payload:
                    self._hot = None
                self.size -= _raw_size(payload)
            else:
                self._payloads[payload] = payload, count - 1

    def issue(
        self, owner: tuple, path: Path, raw: bytes, visible: list[tuple[int, int]], *, full: bool = False, windows=()
    ) -> str | None:
        if len(raw) > MAX_BYTES:
            return None
        item = _Stored(owner, path.resolve(), self._key(raw), tuple(visible), full, tuple(windows))
        if len(raw) + 64 * (len(item.visible) + len(item.windows)) > MAX_CACHE:
            return None
        with _GUARD:
            shared = self._payloads.get(item.payload)
            if shared:
                item = item._replace(payload=shared[0])
            self._hot = (raw, item.payload) if isinstance(item.payload, _Packed) and len(raw) <= 1024 * 1024 else None
            for key, old in reversed(self.refs.items()):
                if old == item:
                    self.refs.move_to_end(key)
                    return key
            key = "R" + uuid.uuid4().hex[:10]
            self._retain(key, item)
            return key

    def _snapshot(self, item: _Stored) -> Snapshot:
        hot = self._hot
        return item.snapshot(hot[0] if hot is not None and hot[1] is item.payload else None)

    def find(self, owner: tuple, path: Path, ref: str | None = None) -> Snapshot:
        if ref is None:
            latest = self.latest(owner, path)
            if latest is None:
                raise ValueError("找不到此会话该文件的读取快照，请先 read 或 grep 获取 ref")
            return latest[1]
        target = path.resolve()
        with _GUARD:
            item = self.refs.get(ref)
            if item is None or (item.owner, item.path) != (owner, target):
                raise ValueError("引用已过期或会话、路径不匹配，请重新 read")
        return self._snapshot(item)

    def latest_entry(self, owner: tuple, path: Path) -> tuple[str, _Stored] | None:
        # 分页缓存和编辑入口只需要引用号或存在性，避免为此解压整份文件。
        target = path.resolve()
        with _GUARD:
            for key, item in reversed(self.refs.items()):
                if item.owner == owner and item.path == target:
                    return key, item
        return None

    def latest(self, owner: tuple, path: Path) -> tuple[str, Snapshot] | None:
        entry = self.latest_entry(owner, path)
        return (entry[0], self._snapshot(entry[1])) if entry else None

    def matching(self, owner: tuple, path: Path, raw: bytes | None) -> tuple[Snapshot, ...]:
        if raw is None or len(raw) > MAX_BYTES:
            return ()
        target = path.resolve()
        payload = self._key(raw)
        with _GUARD:
            shared = self._payloads.get(payload)
            if shared is None:
                return ()
            return tuple(
                value.snapshot(raw)
                for value in self.refs.values()
                if value.payload is shared[0] and value.owner == owner and value.path == target
            )

    def save(self, owner: tuple, path: Path, operations: list[tuple[str | None, dict]]) -> str:
        payload_size = sum(len(str(item)) for _, item in operations)
        if payload_size > 256 * 1024:
            raise ValueError("冲突事务超过 256 KB，拒绝缓存")
        token = "T" + uuid.uuid4().hex[:10]
        with _GUARD:
            self.pending[token] = (owner, path.resolve(), tuple((ref, dict(item)) for ref, item in operations))
            while len(self.pending) > MAX_PENDING:
                self.pending.popitem(last=False)
        return token

    def resume(
        self, owner: tuple, path: Path, token: str, ref: str | None, corrections: list[dict]
    ) -> list[tuple[str | None, dict]]:
        with _GUARD:
            pending = self.pending.get(token)
        if pending is None or pending[:2] != (owner, path.resolve()):
            raise ValueError("事务已过期或与会话、路径不匹配")
        operations = [(old_ref, dict(item)) for old_ref, item in pending[2]]
        changed = set()
        for correction in corrections:
            item = dict(correction)
            number = item.pop("id", None)
            if type(number) is not int or not 1 <= number <= len(operations) or number in changed:
                raise ValueError("修正项需要有效且唯一的 id（原操作序号，从 1 开始）")
            changed.add(number)
            previous = operations[number - 1][1]
            # 仅允许补全明确的单次替换。禁止继承 replaceAll，或把行号套到另一版文件上。
            if set(previous) == {"oldString", "newString"} and all(isinstance(v, str) for v in previous.values()):
                if set(item) == {"oldString"}:
                    # 补充上下文以消歧时不能沿用更短的替换串，否则相邻代码或行尾注释会丢失。
                    old, corrected = previous["oldString"], item["oldString"]
                    if not isinstance(corrected, str) or not corrected:
                        raise ValueError("修正项 oldString 必须为非空字符串")
                    if corrected != old and (
                        old in corrected
                        or len(corrected.splitlines()) > len(old.splitlines())
                        or any(corrected.count(mark) > old.count(mark) for mark in ("#", "//", "/*"))
                    ):
                        raise ValueError("扩大了原文范围，请同时提供保留上下文的 newString")
                    item["newString"] = previous["newString"]
                elif not item:
                    item = dict(previous)
            if not item:
                raise ValueError("仅单次 oldString+newString 可只传 id 重试，其他操作请给出完整修正项")
            operations[number - 1] = (ref, item)
        return operations

    def finish(self, token: str):
        with _GUARD:
            self.pending.pop(token, None)


_FALLBACK = Store()


def state(ctx: dict) -> tuple[Store, tuple]:
    owner = (ctx.get("window_id"), ctx.get("session_id"), str(ctx.get("workdir")))
    ws = ctx.get("services", {}).get("window_state")
    if ws is None:
        return _FALLBACK, owner
    with _GUARD:
        store = ws["get"]("file_edit_v2")
        if (
            getattr(store, "protocol", None) != Store.protocol
            or not callable(getattr(store, "latest_entry", None))
            or not callable(getattr(store, "latest", None))
            or not callable(getattr(store, "matching", None))
        ):
            # 兼容旧快照和事务。热重载只迁移数据，方法由当前模块提供。
            previous = store
            store = Store()
            if (
                getattr(previous, "protocol", None) in (4, 5, 6, 7, 8, 9)
                and isinstance(getattr(previous, "refs", None), OrderedDict)
                and isinstance(getattr(previous, "pending", None), OrderedDict)
                and isinstance(getattr(previous, "size", None), int)
            ):
                migrated: dict[bytes, _Payload] = {}
                for key, item in previous.refs.items():
                    raw = item.raw
                    if raw not in migrated:
                        migrated[raw] = _pack(raw)
                    store._retain(
                        key,
                        _Stored(
                            item.owner,
                            item.path,
                            migrated[raw],
                            item.visible,
                            getattr(item, "full_visible", False),
                            getattr(item, "windows", ()),
                        ),
                    )
                store.pending = previous.pending.copy()
            ws["set"]("file_edit_v2", store)
    return store, owner


def eol(line: str) -> str:
    return next((ending for ending in ("\r\n", "\n", "\r") if line.endswith(ending)), "")


def _visible(snapshot: Snapshot, first: int, last: int) -> bool:
    """编辑区间必须落在本次实际读取过的行内。"""
    return snapshot.full_visible or any(a <= first <= last <= b for a, b in snapshot.visible)


def _locate(base: list[str], live: list[str], first: int, last: int, frames=None):
    """原版和现版都必须能唯一定位。换行风格不作为区分重复行的依据。"""
    if base is live or base == live:
        return first

    # 按行边界查找，避免对每个候选位置都复制整个目标区间。重叠命中也必须算重复。
    def framed(rows):
        return "\n" + "\n".join(row.rstrip("\r\n") for row in rows) + "\n"

    # 批量重定位只构造一次各版本的全文。行列表由本次 execute 持有，缓存不跨事务。
    if frames is None:
        frames = {}
    for rows in (base, live):
        if id(rows) not in frames:
            frames[id(rows)] = framed(rows)
    original, current = frames[id(base)], frames[id(live)]
    for width in range(9):
        lo, hi = max(0, first - width), min(len(base), last + 1 + width)
        window = framed(base[lo:hi])
        if not window.strip():
            continue
        pos = current.find(window)
        if pos < 0:
            break
        if original.find(window) != original.rfind(window) or current.find(window, pos + 1) >= 0:
            continue
        return current.count("\n", 0, pos) + first - lo
    return None


def _line_part(base, live, snapshot, item, ending, frames=None):
    action = item.get("action", "replace")
    insert = action in ("insert_before", "insert_after")
    first = item.get("line") if insert else item.get("start_line")
    last = first if insert else item.get("end_line", first)
    if action not in ("insert_before", "insert_after", "replace", "delete"):
        raise ValueError(f"action 不支持：{action}")
    if type(first) is not int or type(last) is not int:
        raise ValueError("行号必须是整数")
    anchor = item.get("anchor")
    if isinstance(anchor, str) and anchor:
        index = first - 1
        probe = base[index] if 0 <= index < len(base) else ""
        if anchor not in probe:
            hits = [i for i, row in enumerate(base) if anchor in row and _visible(snapshot, i + 1, i + 1)]
            if len(hits) != 1:
                raise ValueError(f"anchor 命中 {len(hits)} 处，行号可能已漂移，请重新 read")
            shift = hits[0] - index
            first += shift
            last += shift
    if first < 1 or last < first or last > len(base):
        raise ValueError(f"快照行范围无效：{first}-{last}")
    if not _visible(snapshot, first, last):
        raise ValueError(f"超出已读取区间，请 read(startline={first},endline={last}) 后重试")
    if insert and ("start_line" in item or "end_line" in item) or not insert and "line" in item:
        raise ValueError("插入用 line；替换和删除用 start_line/end_line")
    text = "" if action == "delete" else item.get("text")
    if not isinstance(text, str) or (insert and not text):
        raise ValueError("必须提供 text；整行删除使用 delete")

    position = _locate(base, live, first - 1, last - 1, frames)
    if position is None:
        raise ValueError(f"目标行 {first}-{last} 已被外部修改或位置不唯一")
    if insert:
        if action == "insert_before":
            if position and (first == 1 or live[position - 1].rstrip("\r\n") != base[first - 2].rstrip("\r\n")):
                raise ValueError(f"插入位置 {first} 前一行已被外部修改")
            start = stop = position
        else:
            if position + 1 < len(live) and (first == len(base) or live[position + 1].rstrip("\r\n") != base[first].rstrip("\r\n")):
                raise ValueError(f"插入位置 {first} 后一行已被外部修改")
            start = stop = position + 1
        local = eol(live[position]) or ending
        prefix = local if start == len(live) and not eol(live[position]) else ""
        body = text.replace("\r\n", "\n").replace("\r", "\n").removesuffix("\n")
        return start, stop, prefix + body.replace("\n", local) + local
    start, stop = position, position + (last - first + 1)
    if action == "delete":
        return start, stop, ""
    # 替换整行时，区间末尾的分隔符属于原文件。内部新增行沿用局部行尾。
    body = text.replace("\r\n", "\n").replace("\r", "\n").removesuffix("\n")
    tail = eol(live[stop - 1])
    if "\n" in body:
        original = "".join(live[start:stop]).removesuffix(tail)
        body = _local_endings(body, original, tail or ending)
    return start, stop, body + tail


def _ranges(snapshot, offsets):
    if snapshot.full_visible:
        return [(0, offsets[-1])]
    spans = list(snapshot.windows)
    spans.extend((offsets[a - 1], offsets[b]) for a, b in snapshot.visible if 1 <= a <= b < len(offsets))
    return _coalesce(spans)


def _coalesce(spans):
    merged = []
    for a, b in sorted(spans):
        if merged and a <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(b, merged[-1][1]))
        elif a < b:
            merged.append((a, b))
    return merged


def _preview(current, offsets, spans, pos):
    """提示只能取自可见区间。长行、截断窗口均不得透出两侧的正文。"""
    index = bisect_right(offsets, pos) - 1
    for a, b in spans:
        if a <= pos < b:
            start = max(a, offsets[index], pos - 36)
            stop = min(b, offsets[index + 1], start + 112)
            return f"{index + 1}:{current[start:stop].rstrip(chr(10) + chr(13))}"
    return ""


class _TextMiss(ValueError):
    """提示仅用于生成下一次调用，绝不将近似结果交给写入路径。"""

    def __init__(self, hint, correction=None, read_range=None):
        self.read_range = read_range
        super().__init__("可见范围内未找到 oldString" + hint)
        self.correction = correction


def _miss_hint(old, current, spans, offsets, search, retry):
    # 已给出精确原文但尚未读到时，只提示行号，不展示未读内容或授予编辑权限。
    if retry and spans != [(0, len(current))]:
        candidates = search.matches(old, [(0, len(current))])
        hit = next(candidates, None)
        if hit and next(candidates, None) is None:
            first = bisect_right(offsets, hit[0])
            last = bisect_right(offsets, hit[1] - 1)
            return _TextMiss(f"。目标在已读范围外，请先 read(startline={first},endline={last})", {}, (first, last))

    # 只作诊断，不把近似结果用作写入坐标。最多搜索两枚原文关键词。
    words = sorted(set(re.findall(r"[\w$]{4,64}", old[:768])), key=lambda s: (-len(s), s))
    for word in words[:2]:
        hits = []
        for a, b in spans:
            pos = current.find(word, a, b)
            if pos >= 0:
                hits.append(pos)
                if len(hits) > 1 or current.find(word, pos + 1, b) >= 0:
                    hits.append(pos)
                    break
        if len(hits) == 1:
            line = bisect_right(offsets, hits[0])
            start, end = offsets[line - 1], offsets[line]
            # 仅展示已完整读过、长度受限且只有行内空白差异的单行候选。
            if retry and end - start <= 112 and any(a <= start and end <= b for a, b in spans):
                candidate = current[start:end].rstrip("\r\n")
                if old not in candidate and old.split() == candidate.split() and "\n" not in old:
                    return _TextMiss(f"。请核对第 {line} 行空白", {"oldString": candidate})
            preview = _preview(current, offsets, spans, hits[0])
            return _TextMiss("。已读原文（行号不属于正文），核对后可直接修正\n" + preview)
    return _TextMiss("。用 grep 查独特片段或按已读行号修改")


class TextSearch:
    """每次提交共用一个检索视图，只有跨行匹配混合行尾时才建立坐标映射。"""

    def __init__(self, current):
        self.current = current
        self.text = None
        self.ending = "\n"
        self.original = self.projected = ()

    def _prepare(self):
        text = self.current
        self.text = text
        if "\r" not in text:
            return
        crlf = text.count("\r\n")
        lf, cr = text.count("\n") - crlf, text.count("\r") - crlf
        if bool(lf) + bool(cr) + bool(crlf) == 1:
            self.ending = "\r\n" if crlf else "\r"
            return
        self.text = text.replace("\r\n", "\n").replace("\r", "\n")
        # 用 CRLF 之后的位置作为边界，左闭右开区间可直接二分。
        self.original = array("L", (m.end() for m in re.finditer("\r\n", text)))
        self.projected = array("L", (pos - i for i, pos in enumerate(self.original, 1)))

    def matches(self, old, spans, many=False):
        text = self.current
        mapped = False
        if "\n" in old:
            if self.text is None:
                self._prepare()
            text = self.text
            old = old.replace("\n", self.ending)
            mapped = bool(self.original)
        for left, right in spans:
            if mapped:
                # 窗口边界若落在 CRLF 内部，排除不完整的换行。
                left -= bisect_right(self.original, left)
                right -= bisect_right(self.original, right + 1)
            while (pos := text.find(old, left, right)) >= 0:
                stop = pos + len(old)
                if mapped:
                    yield pos + bisect_right(self.projected, pos), stop + bisect_right(self.projected, stop)
                else:
                    yield pos, stop
                # 单次替换必须检查相互重叠的候选，如 aaa 中的 aa。全替换保持非重叠语义。
                left = stop if many else pos + 1


def _local_endings(text, original, fallback):
    """保留替换区间逐行的换行风格，新加行沿用该区间最后一个行尾。"""
    if "\n" not in text:
        return text
    endings = [eol(row) for row in lines(original) if eol(row)]
    if not endings:
        return text.replace("\n", fallback)
    chunks = text.split("\n")
    return "".join(part + endings[min(i, len(endings) - 1)] for i, part in enumerate(chunks[:-1])) + chunks[-1]


def _text_parts(item, snapshot, current, offsets, ending, *, hints=True, search=None):
    if set(item) - {'oldString', 'newString', 'old_string', 'new_string', 'replaceAll', 'identifier'}:
        raise ValueError('短串与行参数不可混用')
    old = item.get('oldString', item.get('old_string'))
    new = item.get('newString', item.get('new_string'))
    many = item.get('replaceAll', False)
    names = item.get('identifier', False)
    if not isinstance(old, str) or not old or not isinstance(new, str) or old == new:
        raise ValueError('需要非空 oldString 和不同的 newString')
    if type(many) is not bool or type(names) is not bool:
        raise ValueError('replaceAll 和 identifier 必须为布尔值')
    if names:
        if snapshot.path.suffix.lower() not in ('.py', '.pyw') or not old.isidentifier() or not new.isidentifier():
            raise ValueError('identifier 仅支持 Python 标识符')
        try:
            positions = {offsets[t.start[0] - 1] + t.start[1]
                         for t in tokenize.generate_tokens(io.StringIO(current, newline='').readline)
                         if t.type == tokenize.NAME and t.string == old}
        except (tokenize.TokenError, IndentationError) as exc:
            raise ValueError(f'标识符解析失败：{exc}') from exc
    old = old.replace("\r\n", "\n").replace("\r", "\n")
    new = new.replace("\r\n", "\n").replace("\r", "\n")
    spans = _ranges(snapshot, offsets)
    matches = []
    search = search or TextSearch(current)
    for pos, stop in search.matches(old, spans, many):
        if names and pos not in positions:
            continue
        if matches and not many:
            hint = ""
            if hints:
                examples = [_preview(current, offsets, spans, p) for p in (matches[0][0], pos)]
                hint = "。前两处已读原文如下，能区分时直接按行号修改，保留缩进\n" + "\n".join(examples)
            raise ValueError("可见范围内 oldString 不唯一" + hint)
        replacement = new
        if "\n" in new:
            i = bisect_right(offsets, pos) - 1
            local = eol(current[max(offsets[i], offsets[i + 1] - 2):offsets[i + 1]]) or ending
            replacement = _local_endings(new, current[pos:stop], local)
        matches.append((pos, stop, replacement))
    if not matches:
        retry = set(item) == {"oldString", "newString"}
        if hints:
            raise _miss_hint(old, current, spans, offsets, search, retry)
        raise _TextMiss("")
    return matches


def _render(current, parts):
    out, cursor = [], 0
    for start, stop, text, _ in parts:
        out.extend((current[cursor:start], text))
        cursor = stop
    out.append(current[cursor:])
    return ''.join(out)


def _ordered(parts):
    parts.sort()
    for left, right in zip(parts, parts[1:]):
        if right[0] < left[1] or (right[0] == left[0] and right[0] == right[1] == left[1]):
            raise ValueError(f'第 {left[3]} 项与第 {right[3]} 项区间重叠')
    return parts


def _apply(base, live, snapshot, items):
    parts = []
    ending = next((eol(row) for row in live if eol(row)), '\n')
    offsets = list(accumulate(map(len, live), initial=0))
    for number, item in enumerate(items, 1):
        a, b, text = _line_part(base, live, snapshot, item, ending)
        parts.append((offsets[a], offsets[b], text, number))
    return _render(''.join(live), _ordered(parts))


def _next_scope(spans, parts, result):
    # 仅继承当前磁盘版本已读区间和新写的内容，不把部分读取升级成全文权限。
    spans = _coalesce([*spans, *((a, b) for a, b, _, _ in parts if a < b)])
    mapped = []
    delta = i = 0
    for a, b in spans:
        while i < len(parts) and parts[i][0] < a:
            x, y, text, _ = parts[i]
            mapped.append((x + delta, x + delta + len(text)))
            delta += len(text) - (y - x)
            i += 1
        start = a + delta
        while i < len(parts) and parts[i][0] < b:
            x, y, text, _ = parts[i]
            delta += len(text) - (y - x)
            i += 1
        mapped.append((start, b + delta))
    for x, y, text, _ in parts[i:]:
        mapped.append((x + delta, x + delta + len(text)))
        delta += len(text) - (y - x)
    windows = _coalesce(mapped)
    if "\r" in result and result.count("\r") != result.count("\r\n"):
        # 单独的 CR 也是换行，沿用 StringIO 的精确分行规则。
        offsets = list(accumulate(map(len, lines(result)), initial=0))
        return _scope_from_offsets(windows, offsets)

    # 窗口已排序且互不相交。计数到窗口边界即可，不再为几行修改复制整份文件和行偏移表。
    visible = []
    cursor = breaks = 0
    for a, b in windows:
        breaks += result.count("\n", cursor, a)
        first = breaks + 1 + int(a > 0 and result[a - 1] != "\n")
        breaks += result.count("\n", a, b)
        last = breaks + int(b == len(result) and result[b - 1] != "\n")
        if first <= last:
            visible.append((first, last))
        cursor = b
    return visible, windows


def _scope_from_offsets(windows, offsets):
    visible = []
    for a, b in windows:
        first, last = bisect_left(offsets, a) + 1, bisect_right(offsets, b) - 1
        if first <= last:
            visible.append((first, last))
    return visible, windows


_SPANS = OrderedDict()


def _spans(text):
    key = hashlib.sha256(text.encode('utf-8')).digest()
    with _GUARD:
        if key in _SPANS:
            _SPANS.move_to_end(key)
            return _SPANS[key]
    tree = ast.parse(text)
    result = {node.name: node.end_lineno - node.lineno + 1 for node in ast.walk(tree)
              if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))}
    with _GUARD:
        if len(result) <= 4096:
            _SPANS[key] = result
            while len(_SPANS) > 32:
                _SPANS.popitem(last=False)
    return result


def _validate(path: Path, before: str, after: str):
    if path.suffix.lower() not in (".py", ".pyw") or before == after:
        return ""

    try:
        by_name = _spans(before)
    except SyntaxError:
        return "原文件已有 Python 语法错误，跳过新增语法检查"
    try:
        by_new = _spans(after)
    except SyntaxError as exc:
        raise ValueError(f"ast.parse 失败（第 {exc.lineno} 行）：{exc.msg}") from exc
    warnings = []
    for name, size in by_name.items():
        current = by_new.get(name, size)
        if current > size * 1.5 and current - size > 100:
            warnings.append(f"跨度异常增长 {name}: {size} → {current}")
        elif size >= 8 and current < size / 2:
            warnings.append(f"跨度骤缩 {name}: {size} → {current}")
    return "；".join(warnings[:4])


def commit(ctx, path, expected, data):
    """版本凭据绑定提交用的原始字节，不能用事后再次读取的工作区代替。"""
    if validate := ctx.get("_validate_edit"):
        validate(path, expected, data)
    history = ctx.get("edit_history")
    if history is None:
        _write(path, expected, data)
    else:
        if path.is_symlink():
            raise ValueError("写入路径是符号链接，请编辑其实际目标")
        target = path.resolve()
        with history(target, expected, data):
            _write(target, expected, data)


def _write(path: Path, expected: bytes | None, data: bytes):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=".drifox-", suffix=".tmp")
    tmp = Path(name)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        if expected is None:
            try:
                os.link(tmp, path)
            except FileExistsError as exc:
                raise ValueError("创建期间文件已出现，拒绝覆盖") from exc
        else:
            current = path.read_bytes()
            if current != expected:
                raise ValueError("提交前文件再次变化，未覆盖外部修改，请重试")
            mode = path.stat().st_mode
            if os.name != "nt":
                if not mode & 0o222:
                    raise PermissionError("文件只读")
                tmp.chmod(stat.S_IMODE(mode))
            os.replace(tmp, path)
    except Exception as exc:
        tmp.unlink(missing_ok=True)
        if isinstance(exc, (ValueError, PermissionError)):
            raise
        raise OSError(f"{exc}；临时文件已清理") from exc
    finally:
        tmp.unlink(missing_ok=True)


def verify_payload(ctx, path, payload):
    """核对最终编码的字节。按块回读，校验失败不触发重复写入。"""
    # 小文件在同一把写锁内顺便核对，避免模型再发起一次整文件读取。
    # 显式验收仍不限大小。复用上下文时，不能沿用上一次成功的凭据。
    ctx.pop("write_verified", None)
    if not ctx.get("verify_write") and len(payload) > _AUTO_VERIFY_BYTES:
        return
    try:
        view = memoryview(payload)
        block = 64 * 1024
        with path.open("rb") as saved:
            matches = all(saved.read(block) == view[i:i + block] for i in range(0, len(view), block))
            ctx["write_verified"] = matches and not saved.read(1)
    except FileNotFoundError:
        ctx["write_verified"] = False
    except OSError:
        ctx["write_verified"] = None


def _mixed_write(text, original, fallback):
    """整文件覆盖时保留同位置和未变尾段的行尾，插入/删除不使尾段换行整体错位。"""
    before = lines(original)
    after = lines(text)
    delta = len(before) - len(after)
    suffix = len(after)
    if delta:
        # 从末尾对齐相同的正文。避免重复行导致全文件 SequenceMatcher 退化。
        for old, new in zip(reversed(before), reversed(after)):
            if old.rstrip("\r\n") != new.removesuffix("\n"):
                break
            suffix -= 1
    # 中段按位置沿用原行尾，多出的行沿用前一行。末尾是否换行由新正文决定。
    for j, row in enumerate(after):
        if not row.endswith("\n"):
            continue
        if j >= suffix:
            fallback = eol(before[j + delta]) or fallback
        elif j < suffix + delta:
            fallback = eol(before[j]) or fallback
        after[j] = row[:-1] + fallback
    return "".join(after)


def _decode_write(text: str, baseline: bytes | None, *, original: str | None = None):
    bom = codecs.BOM_UTF8 if baseline and baseline.startswith(codecs.BOM_UTF8) else b""
    if baseline:
        old = decode(baseline) if original is None else original
        if old == text:
            return baseline
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        if "\r" in old:
            pairs = old.count("\r\n")
            cr, lf = old.count("\r") - pairs, old.count("\n") - pairs
            if bool(pairs) + bool(cr) + bool(lf) > 1:
                ending = "\n" if lf >= max(pairs, cr) else ("\r\n" if pairs >= cr else "\r")
                text = _mixed_write(text, old, ending)
            else:
                text = text.replace("\n", "\r\n" if pairs else "\r")
    return bom + text.encode("utf-8")


def execute(
    ctx: dict,
    path: Path,
    operations: list[tuple[str | None, dict]],
    *,
    resume: str = "",
    correction_ref: str | None = None,
    corrections: list[dict] | None = None,
    suggested: list[dict] | None = None,
    diff_fn=difflib.unified_diff,
):
    store, owner = state(ctx)
    with lock(path):
        # 与 finish 在同一把锁内，避免并发重试重复消费成功的事务。
        if resume:
            operations = store.resume(owner, path, resume, correction_ref, corrections or [])
        expected = path.read_bytes() if path.exists() else None
        current = decode(expected) if expected is not None else ""
        rows = lines(current)
        offsets = list(accumulate(map(len, rows), initial=0))
        ending = next((eol(row) for row in rows if eol(row)), "\n")
        errors, parts, missing_ranges = [], [], []
        search = TextSearch(current)
        matching = store.matching(owner, path, expected)
        spans = _coalesce(span for snap in matching for span in _ranges(snap, offsets))
        full = spans == [(0, len(current))]
        snapshots = {}
        frames = {}

        def save_pending():
            if None not in snapshots:
                return store.save(owner, path, operations)
            # 固定未显式修正项的快照。补读时不能扩大 replaceAll 范围，
            # 也不能将旧行号套在新版上。失败项仍可在补读后修正。
            original = snapshots[None][0]
            key = store.issue(owner, path, original.raw, original.visible,
                              full=original.full_visible, windows=original.windows)
            pinned = [(ref if ref is not None else key, item) for ref, item in operations]
            return store.save(owner, path, pinned)

        for number, (ref, item) in enumerate(operations, 1):
            try:
                if ref not in snapshots:
                    snap = store.find(owner, path, ref)
                    if ref is None and snap.raw != expected:
                        raise ValueError("文件自最近一次读取或编辑后已被外部修改，请先 read 或 grep 获取最新 ref")
                    if ref is None and len(matching) > 1:
                        # 省略 ref 时可跨已读区间操作，显式 ref 仍只匹配指定快照。
                        if full:
                            snap = snap._replace(full_visible=True)
                        else:
                            visible, windows = _scope_from_offsets(spans, offsets)
                            snap = snap._replace(visible=tuple(visible), windows=tuple(windows))
                    base = rows if snap.raw == expected else lines(decode(snap.raw))
                    snapshots[ref] = snap, base
                snap, base = snapshots[ref]
                if any(k in item for k in ('oldString', 'old_string', 'newString', 'new_string', 'replaceAll', 'identifier')):
                    if base is not rows:
                        if resume:
                            raise ValueError("事务中的短串快照已变化，请核对后显式修正该项")
                        # 仅短串可在新版本重新匹配。旧行号始终以原快照为基准定位。
                        latest = store.latest(owner, path)
                        if latest is None or latest[1].raw != expected:
                            raise ValueError("短串快照已变化，请重新 grep 或 read")
                        snap = latest[1]
                    for a, b, text in _text_parts(
                        item, snap, current, offsets, ending, hints=len(errors) < 3, search=search
                    ):
                        parts.append((a, b, text, number))
                else:
                    a, b, text = _line_part(base, rows, snap, item, ending, frames)
                    parts.append((offsets[a], offsets[b], text, number))
            except ValueError as exc:
                if isinstance(exc, _TextMiss) and exc.correction is not None and suggested is not None:
                    suggested.append({"id": number, **exc.correction})
                    if exc.read_range:
                        missing_ranges.append(exc.read_range)
                errors.append((number, f"#{number}: {exc}"))
        if errors:
            token = save_pending()
            note = "\n".join(message for _, message in errors)
            # 多个相邻目标只需一次短读。远距离目标和超长行仍分开提示，避免大段无关内容。
            if 1 < len(missing_ranges) == len(errors):
                first = min(a for a, _ in missing_ranges)
                last = max(b for _, b in missing_ranges)
                if last - first < 16 and offsets[last] - offsets[first - 1] <= 1024:
                    ids = "、".join(f"#{number}" for number, _ in errors)
                    note = f"{ids} 在已读范围外。下一步只调用一次 read(startline={first},endline={last})，读完再续改"
            return False, current, note, token, errors
        try:
            result = _render(current, _ordered(parts))
            if result == current:
                raise ValueError('无有效修改，请检查 edits 或替换内容')
            if "\0" in result:
                raise ValueError('拒绝写入 NUL')
            notes = _validate(path, current, result)
            data = (codecs.BOM_UTF8 if expected and expected.startswith(codecs.BOM_UTF8) else b'') + result.encode('utf-8')
            # 已读全文的修改无需再拆分整份结果计算可见区间。
            visible, windows = ([], []) if full else _next_scope(spans, parts, result)
            commit(ctx, path, expected, data)
            verify_payload(ctx, path, data)
        except (ValueError, OSError, UnicodeDecodeError) as exc:
            token = save_pending()
            detail = [(0, str(exc))]
            return False, current, str(exc), token, detail
        store.finish(resume) if resume else None
        ref = store.issue(owner, path, data, visible, full=full, windows=windows)
        diff = "\n".join(
            diff_fn(current.splitlines(), result.splitlines(), fromfile=str(path), tofile=str(path), lineterm="")
        )
        return True, result, notes, "", [(0, diff), (0, ref), (0, len(parts))]


# ── 便捷入口（测试与外部直接调用）──────────────────────────────────

def apply(base: str, edits: list[dict], visible) -> str:
    """在内存快照上按可见范围应用一批行编辑。"""
    snap = Snapshot((), Path("_memory_"), base.encode("utf-8"), tuple(visible), False)
    return _apply(lines(base), lines(base), snap, list(edits))


def merge(base: str, current: str, desired: str) -> str:
    """三方合并：外部改动与期望改动不重叠才合并，否则拒绝。"""
    def changes(target):
        ops = difflib.SequenceMatcher(a=base, b=target, autojunk=False).get_opcodes()
        return [(a, b, target[c:d]) for tag, a, b, c, d in ops if tag != "equal"]

    if current == desired:
        return current
    left, right = changes(current), changes(desired)
    for a, b, _ in left:
        for u, v, _ in right:
            if (a == b == u == v and a == u) or max(a, u) < min(b, v):
                raise ValueError("目标区间已被外部修改；请重新读取冲突位置后重试")
    result = base
    for start, end, text in reversed(sorted(left + right)):
        result = result[:start] + text + result[end:]
    return result


def edit(ctx: dict, path: Path, ref: str, edits: list[dict]):
    """按引用提交编辑；失败抛错，成功返回 (新文本, 提示)。"""
    ok, result, note, _token, _details = execute(ctx, path, [(ref, item) for item in edits])
    if not ok:
        raise ValueError(note)
    return result, note
