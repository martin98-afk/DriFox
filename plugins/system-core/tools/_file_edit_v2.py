"""文件操作的快照、定位、合并、事务恢复与原子提交内核。"""
from __future__ import annotations

import ast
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


def lock(path: Path):
    return _LOCKS[hash(path.resolve()) % len(_LOCKS)]


class Snapshot(NamedTuple):
    owner: tuple
    path: Path
    raw: bytes
    visible: tuple[tuple[int, int], ...]
    full_visible: bool = False
    windows: tuple[tuple[int, int], ...] = ()  # 半开字符区间，不允许整行操作


class Store:
    protocol = 5

    def __init__(self):
        self.refs: OrderedDict[str, Snapshot] = OrderedDict()
        self.pending: OrderedDict[str, tuple] = OrderedDict()
        self.size = 0

    def issue(self, owner: tuple, path: Path, raw: bytes, visible: list[tuple[int, int]], *, full: bool = False, windows=()) -> str | None:
        if len(raw) > MAX_BYTES:
            return None
        item = Snapshot(owner, path.resolve(), raw, tuple(visible), full, tuple(windows))
        with _GUARD:
            for key, old in reversed(self.refs.items()):
                if old == item:
                    self.refs.move_to_end(key)
                    return key
            key = "R" + uuid.uuid4().hex[:10]
            self.refs[key] = item
            self.size += len(raw) + 64 * (len(item.visible) + len(item.windows))
            while self.size > MAX_CACHE or len(self.refs) > 128:
                _, old = self.refs.popitem(last=False)
                self.size -= len(old.raw) + 64 * (len(old.visible) + len(old.windows))
            return key

    def find(self, owner: tuple, path: Path, ref: str | None = None) -> Snapshot:
        target = path.resolve()
        with _GUARD:
            if ref is None:
                latest = self.latest(owner, target)
                if latest is None:
                    raise ValueError("找不到此会话该文件的读取快照，请先 read 或 grep 获取 ref")
                return latest[1]
            item = self.refs.get(ref)
            if item is None or (item.owner, item.path) != (owner, target):
                raise ValueError("引用已过期或会话、路径不匹配，请重新 read")
            return item

    def latest(self, owner: tuple, path: Path) -> tuple[str, Snapshot] | None:
        target = path.resolve()
        with _GUARD:
            return next(((key, value) for key, value in reversed(self.refs.items())
                         if value.owner == owner and value.path == target), None)

    def matching(self, owner: tuple, path: Path, raw: bytes | None) -> tuple[Snapshot, ...]:
        if raw is None:
            return ()
        target = path.resolve()
        with _GUARD:
            return tuple(value for value in self.refs.values()
                         if value.owner == owner and value.path == target and value.raw == raw)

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

    def resume(self, owner: tuple, path: Path, token: str, ref: str | None, corrections: list[dict]) -> list[tuple[str | None, dict]]:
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
        if (
            getattr(store, "protocol", None) != Store.protocol
            or not callable(getattr(store, "latest", None))
            or not callable(getattr(store, "matching", None))
        ):
            # v4 和 v5 的快照、事务格式相同。热重载只迁移数据，方法由当前模块提供。
            previous = store
            store = Store()
            if (
                getattr(previous, "protocol", None) in (4, 5)
                and isinstance(getattr(previous, "refs", None), OrderedDict)
                and isinstance(getattr(previous, "pending", None), OrderedDict)
                and isinstance(getattr(previous, "size", None), int)
            ):
                store.refs = previous.refs.copy()
                store.pending = previous.pending.copy()
                store.size = previous.size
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
    if base is live or base == live:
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


def _line_part(base, live, snapshot, item, ending):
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
            if position and (first == 1 or live[position - 1].rstrip("\r\n") != base[first - 2].rstrip("\r\n")):
                raise ValueError(f"插入位置 {first} 前一行已被外部修改")
            start = stop = position
            keeps = bool(position and eol(live[position - 1]))
        else:
            if position + 1 < len(live) and (first == len(base) or live[position + 1].rstrip("\r\n") != base[first].rstrip("\r\n")):
                raise ValueError(f"插入位置 {first} 后一行已被外部修改")
            start = stop = position + 1
            keeps = bool(eol(live[position]))
        return start, stop, _replacement(text, action, ending, start == len(live), keeps)
    else:
        start, stop = position, position + (last - first + 1)
        return start, stop, _replacement(text, action, ending, False, bool(eol(live[stop - 1])))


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


def _text_parts(item, snapshot, current, offsets, ending):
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
    old = old.replace('\r\n', '\n').replace('\r', '\n').replace('\n', ending)
    new = new.replace('\r\n', '\n').replace('\r', '\n').replace('\n', ending)
    matches = []
    for left, right in _ranges(snapshot, offsets):
        while (pos := current.find(old, left, right)) >= 0:
            left = pos + len(old)
            if names and pos not in positions:
                continue
            if matches and not many:
                raise ValueError('可见范围内 oldString 不唯一，请补充上下文或用 replaceAll')
            matches.append((pos, left, new))
    if not matches:
        raise ValueError('可见范围内未找到 oldString')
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
    offsets = list(accumulate(map(len, lines(result)), initial=0))
    visible = []
    from bisect import bisect_left, bisect_right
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


def _decode_write(text: str, baseline: bytes | None):
    bom = codecs.BOM_UTF8 if baseline and baseline.startswith(codecs.BOM_UTF8) else b""
    if baseline:
        old = decode(baseline)
        ending = next((eol(line) for line in lines(old) if eol(line)), "\n")
        text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\n", ending)
    return bom + text.encode("utf-8")


def execute(
    ctx: dict,
    path: Path,
    operations: list[tuple[str | None, dict]],
    *,
    resume: str = "",
    correction_ref: str | None = None,
    corrections: list[dict] | None = None,
    diff_fn=difflib.unified_diff,
):
    store, owner = state(ctx)
    if resume:
        operations = store.resume(owner, path, resume, correction_ref, corrections or [])
    with lock(path):
        expected = path.read_bytes() if path.exists() else None
        current = decode(expected) if expected is not None else ""
        rows = lines(current)
        offsets = list(accumulate(map(len, rows), initial=0))
        ending = next((eol(row) for row in rows if eol(row)), "\n")
        errors, parts = [], []
        matching = store.matching(owner, path, expected)
        spans = [span for snap in matching for span in _ranges(snap, offsets)]
        snapshots = {}
        for number, (ref, item) in enumerate(operations, 1):
            try:
                if ref not in snapshots:
                    snap = store.find(owner, path, ref)
                    if ref is None and snap.raw != expected:
                        raise ValueError("文件自最近一次读取或编辑后已被外部修改，请先 read 或 grep 获取最新 ref")
                    if ref is None and len(matching) > 1:
                        # 省略 ref 时可跨已读区间操作，显式 ref 仍只匹配指定快照。
                        visible, windows = _next_scope(spans, [], current)
                        snap = snap._replace(visible=tuple(visible), windows=tuple(windows))
                    base = rows if snap.raw == expected else lines(decode(snap.raw))
                    snapshots[ref] = snap, base
                snap, base = snapshots[ref]
                if any(k in item for k in ('oldString', 'old_string', 'newString', 'new_string', 'replaceAll', 'identifier')):
                    if base is not rows:
                        # 仅短串可在新版本重新匹配。旧行号始终以原快照为基准定位。
                        latest = store.latest(owner, path)
                        if latest is None or latest[1].raw != expected:
                            raise ValueError("短串快照已变化，请重新 grep 或 read")
                        snap = latest[1]
                    for a, b, text in _text_parts(item, snap, current, offsets, ending):
                        parts.append((a, b, text, number))
                else:
                    a, b, text = _line_part(base, rows, snap, item, ending)
                    parts.append((offsets[a], offsets[b], text, number))
            except ValueError as exc:
                errors.append((number, f"#{number}: {exc}"))
        if errors:
            token = store.save(owner, path, operations)
            return False, current, "\n".join(message for _, message in errors), token, errors
        try:
            result = _render(current, _ordered(parts))
            if result == current:
                raise ValueError('无有效修改，请检查 edits 或替换内容')
            if "\0" in result:
                raise ValueError('拒绝写入 NUL')
            notes = _validate(path, current, result)
            data = (codecs.BOM_UTF8 if expected and expected.startswith(codecs.BOM_UTF8) else b'') + result.encode('utf-8')
            visible, windows = _next_scope(spans, parts, result)
            _write(path, expected, data)
            verify_payload(ctx, path, data)
        except (ValueError, OSError, UnicodeDecodeError) as exc:
            token = store.save(owner, path, operations)
            detail = [(0, str(exc))]
            return False, current, str(exc), token, detail
        store.finish(resume) if resume else None
        ref = store.issue(owner, path, data, visible, windows=windows)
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
