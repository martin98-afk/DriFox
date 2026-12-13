"""文件操作的快照、定位、合并、事务恢复与原子提交内核。"""
from __future__ import annotations

import ast
import codecs
import difflib
import io
import os
import stat
import tempfile
import threading
import uuid
from collections import OrderedDict
from typing import NamedTuple
from pathlib import Path

MAX_BYTES = 4 * 1024 * 1024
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


def lock(path: Path):
    return _LOCKS[hash(path.resolve()) % len(_LOCKS)]


class Snapshot(NamedTuple):
    owner: tuple
    path: Path
    raw: bytes
    visible: tuple[tuple[int, int], ...]
    full_visible: bool = False


class Store:
    def __init__(self):
        self.refs: OrderedDict[str, Snapshot] = OrderedDict()
        self.pending: OrderedDict[str, tuple] = OrderedDict()
        self.size = 0

    def issue(self, owner: tuple, path: Path, raw: bytes, visible: list[tuple[int, int]], *, full: bool = False) -> str | None:
        if len(raw) > MAX_BYTES:
            return None
        item = Snapshot(owner, path.resolve(), raw, tuple(visible), full)
        with _GUARD:
            for key, old in reversed(self.refs.items()):
                if old == item:
                    self.refs.move_to_end(key)
                    return key
            key = "R" + uuid.uuid4().hex[:10]
            self.refs[key] = item
            self.size += len(raw) + 64 * len(item.visible)
            while self.size > MAX_CACHE or len(self.refs) > 128:
                _, old = self.refs.popitem(last=False)
                self.size -= len(old.raw) + 64 * len(old.visible)
            return key

    def find(self, owner: tuple, path: Path, ref: str | None = None) -> Snapshot:
        target = path.resolve()
        with _GUARD:
            if ref is None:
                item = next((value for value in reversed(self.refs.values())
                             if value.owner == owner and value.path == target and value.full_visible), None)
                if item is None:
                    raise ValueError("找不到此会话该文件的完整读取快照，请先 read 全文")
                return item
            item = self.refs.get(ref)
            if item is None or (item.owner, item.path) != (owner, target):
                raise ValueError("引用已过期或会话、路径不匹配，请重新 read")
            return item

    def save(self, owner: tuple, path: Path, operations: list[tuple[str, dict]]) -> str:
        payload_size = sum(len(str(item)) for _, item in operations)
        if payload_size > 256 * 1024:
            raise ValueError("冲突事务超过 256 KB，拒绝缓存")
        token = "T" + uuid.uuid4().hex[:10]
        with _GUARD:
            self.pending[token] = (owner, path.resolve(), tuple((ref, dict(item)) for ref, item in operations))
            while len(self.pending) > MAX_PENDING:
                self.pending.popitem(last=False)
        return token

    def resume(self, owner: tuple, path: Path, token: str, ref: str, corrections: list[dict]) -> list[tuple[str, dict]]:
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
        if store is None:
            store = Store()
            ws["set"]("file_edit_v2", store)
    return store, owner


def eol(line: str) -> str:
    return next((ending for ending in ("\r\n", "\n", "\r") if line.endswith(ending)), "")


def _visible(snapshot: Snapshot, first: int, last: int) -> bool:
    """编辑区间必须落在本次实际读取过的行内。"""
    return snapshot.full_visible or any(a <= first <= last <= b for a, b in snapshot.visible)


def _locate(base: list[str], live: list[str], first: int, last: int):
    """定位完整原行区间：严格匹配优先，失败后再忽略行尾差异重试。

    窗口从 0 行上下文逐步扩大；只有唯一命中才返回，重复样板行不会被猜位置。
    """
    if base == live:
        return first
    stripped = None
    for width in range(0, 9):
        lo, hi = max(0, first - width), min(len(base), last + 1 + width)
        window = base[lo:hi]
        if not window or not any(row.strip() for row in window):
            continue
        span = len(window)
        hits = [i for i in range(len(live) - span + 1) if live[i:i + span] == window]
        if len(hits) == 1:
            return hits[0] + (first - lo)
        if not hits:
            if stripped is None:
                stripped = [row.rstrip("\r\n") for row in live]
            plain = [row.rstrip("\r\n") for row in window]
            hits = [i for i in range(len(live) - span + 1) if stripped[i:i + span] == plain]
            if len(hits) == 1:
                return hits[0] + (first - lo)
            if not hits:
                break
    return None


def _replacement(text: str, action: str, ending: str, at_end: bool, keeps_newline: bool):
    normalized = text.replace("\r\n", "\n").replace("\r", "\n").replace("\n", ending)
    if normalized.endswith(ending):
        normalized = normalized[: -len(ending)]
    if action == "delete":
        return ""
    if action in ("insert_before", "insert_after"):
        if at_end:
            return ("" if keeps_newline else ending) + normalized + ending
        return normalized + ending
    return normalized + (ending if keeps_newline else "")


def _apply(base: list[str], live: list[str], snapshot: Snapshot, items: list[dict]):
    ending = next((eol(row) for row in live if eol(row)), "\n")
    parts = []
    for number, item in enumerate(items, 1):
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
            raise ValueError("超出已读取区间，请先 read 对应代码")
        if insert and ("start_line" in item or "end_line" in item) or not insert and "line" in item:
            raise ValueError("插入用 line；替换和删除用 start_line/end_line")
        text = "" if action == "delete" else item.get("text")
        if not isinstance(text, str) or (insert and not text):
            raise ValueError("必须提供 text；整行删除使用 delete")

        position = _locate(base, live, first - 1, last - 1)
        if position is None:
            raise ValueError(f"目标行 {first}-{last} 已被外部修改或位置不唯一")
        if insert:
            if action == "insert_before":
                if position and live[position - 1].rstrip("\r\n") != base[first - 2].rstrip("\r\n"):
                    raise ValueError(f"插入位置 {first} 前一行已被外部修改")
                start = stop = position
                keeps = bool(position and eol(live[position - 1]))
            else:
                if position + 1 < len(live) and live[position + 1].rstrip("\r\n") != base[first].rstrip("\r\n"):
                    raise ValueError(f"插入位置 {first} 后一行已被外部修改")
                start = stop = position + 1
                keeps = not eol(live[position])
            parts.append((start, stop, _replacement(text, action, ending, start == len(live), keeps), number))
        else:
            start, stop = position, position + (last - first + 1)
            parts.append((start, stop, _replacement(text, action, ending, False, bool(eol(live[stop - 1]))), number))

    ordered = sorted(parts)
    for left, right in zip(ordered, ordered[1:]):
        if right[0] < left[1] or (right[0] == left[0] and right[0] == right[1] == left[1]):
            raise ValueError(f"第 {left[3]} 项与第 {right[3]} 项区间重叠")
    output, cursor = [], 0
    for start, stop, replacement, _ in ordered:
        output.extend(live[cursor:start])
        output.append(replacement)
        cursor = stop
    output.extend(live[cursor:])
    return "".join(output)


def _validate(path: Path, before: str, after: str):
    if path.suffix.lower() not in (".py", ".pyw") or before == after:
        return ""

    def spans(text):
        tree = ast.parse(text)
        return {(node.name, getattr(node, "lineno", 0)): node.end_lineno - node.lineno + 1
                for node in ast.walk(tree) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))}

    try:
        old = spans(before)
    except SyntaxError:
        return "原文件已有 Python 语法错误，跳过新增语法检查"
    try:
        new = spans(after)
    except SyntaxError as exc:
        raise ValueError(f"ast.parse 失败（第 {exc.lineno} 行）：{exc.msg}") from exc
    warnings = []
    by_name = {name: size for (name, _), size in old.items()}
    by_new = {name: size for (name, _), size in new.items()}
    for name, size in by_name.items():
        current = by_new.get(name, size)
        if current > size * 1.5 and current - size > 100:
            warnings.append(f"跨度异常增长 {name}: {size} → {current}")
        elif size >= 8 and current < size / 2:
            warnings.append(f"跨度骤缩 {name}: {size} → {current}")
    return "；".join(warnings[:4])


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


def _decode_write(text: str, baseline: bytes | None):
    bom = codecs.BOM_UTF8 if baseline and baseline.startswith(codecs.BOM_UTF8) else b""
    if baseline:
        old = decode(baseline)
        ending = next((eol(line) for line in lines(old) if eol(line)), "\n")
        text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\n", ending)
    return bom + text.encode("utf-8")


def execute(ctx: dict, path: Path, operations: list[tuple[str, dict]], *, resume: str = "", correction_ref: str = "", corrections: list[dict] | None = None):
    store, owner = state(ctx)
    if resume:
        operations = store.resume(owner, path, resume, correction_ref, corrections or [])
    with lock(path):
        expected = path.read_bytes() if path.exists() else None
        current = decode(expected) if expected is not None else ""
        rows = lines(current)
        result = current
        errors = []
        snapshots = {}
        compiled = []
        for number, (ref, item) in enumerate(operations, 1):
            try:
                snap = store.find(owner, path, ref)
                base = decode(snap.raw)
                snapshots[ref] = snap
                updated = _apply(lines(base), lines(result), snap, [item])
                result = updated
                compiled.append((ref, item))
            except (ValueError, UnicodeDecodeError) as exc:
                errors.append((number, f"#{number}: {exc}"))
        if errors:
            token = store.save(owner, path, operations)
            return False, current, "\n".join(message for _, message in errors), token, errors
        try:
            notes = _validate(path, current, result)
            data = _decode_write(result, expected)
            _write(path, expected, data)
        except (ValueError, OSError, UnicodeDecodeError) as exc:
            token = store.save(owner, path, operations)
            detail = [(0, str(exc))]
            return False, current, str(exc), token, detail
        store.finish(resume) if resume else None
        # 提交后签发完整版本，后续同轮 edit 无需重读。
        ref = store.issue(owner, path, data, [(1, max(1, len(lines(result))))], full=True)
        diff = "\n".join(difflib.unified_diff(current.splitlines(), result.splitlines(), fromfile=str(path), tofile=str(path), lineterm=""))
        return True, result, notes, "", [(0, diff), (0, ref)]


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
