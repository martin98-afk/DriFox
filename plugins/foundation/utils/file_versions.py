"""编辑版本库。每次操作一份不可变清单，块按内容共享，任意版本可独立校验。"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import stat
import tempfile
import threading
import time
import zlib
from collections import OrderedDict
from pathlib import Path

# 文件锁覆盖备份、提交和还原。仓库锁只串行化对象发布与回收，不跨工具调用持有。
STORE_LOCK = threading.RLock()
_LOCKS = [threading.RLock() for _ in range(127)]
_ACTIVE: set[Path] = set()
_BLOCK = 128 * 1024
_FINE = 16 * 1024
# 只缓存近期内容的分块边界，不持有原文。缓存失效最多造成额外分块，不影响独立恢复。
_LAYOUTS: OrderedDict[str, tuple[int, ...]] = OrderedDict()
_HASH = re.compile("[0-9a-f]{64}")


def file_lock(path):
    return _LOCKS[hash(Path(path).resolve()) % len(_LOCKS)]


def digest(data):
    return hashlib.sha256(data).hexdigest()


def _layout(data, previous, cuts):
    """首尾各找一次未改动的块。插入和删除只移动尾部边界，不重新切分整个文件。"""
    start, end = 0, len(data)
    tail = []
    if previous and cuts:
        for stop in cuts:
            if stop - start < _FINE or stop > end or not data.startswith(previous[start:stop], start):
                break
            yield stop
            start = stop
        right = len(previous)
        for left in reversed((0, *cuts[:-1])):
            size = right - left
            if (
                size < _FINE
                or left < start
                or size > end - start
                or not data.endswith(previous[left:right], start, end)
            ):
                break
            tail.append(end)
            right, end = left, end - size
        # 首次改动的大块进一步拆成局部小块。相邻小编辑只需发布这一段。
        while min(right, end) - start >= 2 * _FINE and data.startswith(previous[start : start + _FINE], start):
            start += _FINE
            yield start
        while min(right, end) - start >= 2 * _FINE and data.endswith(previous[right - _FINE : right], start, end):
            tail.append(end)
            end -= _FINE
            right -= _FINE
    while start < end:
        start = min(start + _BLOCK, end)
        yield start
    yield from reversed(tail)


def _sync_parent(path):
    if os.name == "nt":
        return
    try:
        fd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    except OSError:
        # 部分文件系统不支持目录 fsync。
        pass


def _publish(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=".pending-")
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
        _sync_parent(path)
    finally:
        Path(name).unlink(missing_ok=True)


def object_path(root, key):
    if not isinstance(key, str) or not _HASH.fullmatch(key):
        raise ValueError("备份块标识无效")
    return root / ".objects" / key[:2] / key[2:]


def _read_block(path, key):
    if path.is_symlink() or path.stat().st_size > _BLOCK + 1:
        raise ValueError("备份块非法")
    encoded = path.read_bytes()
    if encoded[:1] == b"z":
        stream = zlib.decompressobj()
        block = stream.decompress(encoded[1:], _BLOCK + 1)
        if not stream.eof or stream.unused_data or len(block) > _BLOCK:
            raise ValueError("备份块压缩格式损坏")
    elif encoded[:1] == b"r":
        block = encoded[1:]
    else:
        raise ValueError("未知备份块格式")
    if digest(block) != key:
        raise ValueError("备份块校验失败")
    return block


def _store_image(root, data, seen, previous=None, old_cuts=()):
    if data is None:
        return None
    content_id = digest(data)
    cuts = _LAYOUTS.get(content_id)
    if cuts is None:
        cuts = tuple(_layout(data, previous, old_cuts))
        if len(cuts) <= min(16384, len(data) // _FINE + 64):
            _LAYOUTS[content_id] = cuts
            if len(_LAYOUTS) > 128:
                _LAYOUTS.popitem(last=False)
    else:
        _LAYOUTS.move_to_end(content_id)
    keys = []
    start = 0
    for end in cuts:
        block = data[start:end]
        start = end
        key = digest(block)
        keys.append(key)
        if key in seen:
            continue
        path = object_path(root, key)
        if path.exists():
            try:
                _read_block(path, key)
                seen.add(key)
                continue
            except ValueError, zlib.error:
                # 可从已知原文修复损坏的共享块。
                pass
        compressed = zlib.compress(block, 1)
        encoded = b"z" + compressed if len(compressed) < len(block) else b"r" + block
        _publish(path, encoded)
        _read_block(path, key)
        seen.add(key)
    return {"size": len(data), "sha256": content_id, "blocks": keys}


def save_version(root, target, before, after, *, mode, session="", call="", tool="", pin=False):
    """调用方在文件锁内传入原始字节。None 表示不存在，空字节表示已有空文件。"""
    with STORE_LOCK:
        seen = set()
        original = _store_image(root, before, seen)
        cuts = _LAYOUTS.get(original["sha256"], ()) if original else ()
        record = {
            "version": 1,
            "created": time.time_ns(),
            "path": str(target),
            "mode": mode,
            "session": session,
            "call": call,
            "tool": tool,
            "before": original,
            "after": _store_image(root, after, seen, before, cuts),
        }
        raw = json.dumps(record, separators=(",", ":"), sort_keys=True).encode()
        folder = ".pins" if pin else digest(session.encode())[:24]
        path = root / folder / (digest(raw) + (".pin" if pin else ".dfx"))
        _publish(path, raw)
        manifest(path, target)
        if pin:
            _ACTIVE.add(path)
        return path


def manifest(path, target=None):
    if path.is_symlink():
        raise ValueError("备份清单不可为链接")
    raw = path.read_bytes()
    if digest(raw) != path.stem:
        raise ValueError("备份清单校验失败")
    record = json.loads(raw)
    if record["version"] != 1 or (target is not None and record["path"] != str(target)):
        raise ValueError("备份版本或目标不匹配")
    return record


def release_version(path):
    path = Path(path)
    if path.suffix not in (".dfx", ".pin") or not _HASH.fullmatch(path.stem):
        raise ValueError("版本路径无效")
    with STORE_LOCK:
        _ACTIVE.discard(path)
        path.unlink(missing_ok=True)


def read_snapshot(path, after=False, target=None):
    """新格式和已有 .bak 统一返回原始字节；创建之前的状态为 None。"""
    path = Path(path)
    with STORE_LOCK:
        if path.suffix not in (".dfx", ".pin"):
            if after and path.with_suffix(".deleted").is_file():
                return None
            source = path.with_suffix(".after.bak") if after else path
            if source.is_symlink():
                raise ValueError("备份不可为链接")
            data = source.read_bytes()
            if not after and path.name.endswith(".created.bak"):
                if data:
                    raise ValueError("新建文件备份标记与内容不符")
                return None
            return data
        try:
            image = manifest(path, target)["after" if after else "before"]
            if image is None:
                return None
            root = path.parent.parent
            data = b"".join(_read_block(object_path(root, k), k) for k in image["blocks"])
            if len(data) != image["size"] or digest(data) != image["sha256"]:
                raise ValueError("备份版本校验失败")
            return data
        except (zlib.error, KeyError, TypeError) as exc:
            raise ValueError("备份数据已损坏") from exc


def file_state(path):
    """只允许还原明确的普通文件，拒绝链接、父目录跳转以及跨路径硬链接。"""
    if (
        not path.is_absolute()
        or path.is_symlink()
        or path.resolve() != path
        or ".git" in (p.lower() for p in path.parts)
    ):
        raise ValueError("目标已改变或路径不支持还原")
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError("目标不是独立普通文件")
    return info.st_size, info.st_mtime_ns, info.st_ino, stat.S_IMODE(info.st_mode), info.st_ctime_ns, info.st_dev


def current_bytes(path, state):
    data = path.read_bytes() if state is not None else None
    if file_state(path) != state:
        raise ValueError("读取期间目标发生变化")
    return data


def atomic_restore(path, expected, desired, state, mode):
    """在目标目录准备内容，提交前重验身份与字节。创建时不可覆盖抢先出现的文件。"""

    def check():
        if file_state(path) != state or current_bytes(path, state) != expected:
            raise ValueError("提交前文件已变化，停止还原")

    if state is not None and not state[3] & 0o222:
        raise PermissionError("目标文件只读")
    if desired == expected:
        check()
        return
    if desired is None:
        check()
        path.unlink()
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, name = tempfile.mkstemp(dir=path.parent, prefix=".drifox-restore-")
        tmp = Path(name)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(desired)
                stream.flush()
                os.fsync(stream.fileno())
            tmp.chmod((state[3] if state else mode) & 0o777)
            check()
            if state is None:
                os.link(tmp, path)
            else:
                os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)
    _sync_parent(path)
    if current_bytes(path, file_state(path)) != desired:
        raise OSError("还原后回读不一致，已保留恢复版本")


def _merge(base, current, desired):
    """以编辑后版本为基准，反向应用不相交的文本更改。冲突时不插入冲突标记。"""
    from difflib import SequenceMatcher

    if current == base or current == desired:
        return desired
    if base == desired:
        return current
    if None in (base, current, desired):
        raise ValueError("文件的创建或删除与后续操作冲突")
    if any(b"\0" in data for data in (base, current, desired)):
        raise ValueError("二进制文件有后续改动")

    def split(data):
        return io.StringIO(data.decode("utf-8"), newline="").readlines()

    source = split(base)

    def changes(data):
        lines = split(data)
        # 对重复行很多的大文件先剥离相同前后缀，避免 SequenceMatcher 对整份文件做平方级比较。
        left, right, end = 0, len(source), len(lines)
        while left < min(right, end) and source[left] == lines[left]:
            left += 1
        while left < min(right, end) and source[right - 1] == lines[end - 1]:
            right -= 1
            end -= 1
        matcher = SequenceMatcher(None, source[left:right], lines[left:end], autojunk=max(right, end) - left > 2000)
        return [
            (left + a, left + b, lines[left + c : left + d])
            for tag, a, b, c, d in matcher.get_opcodes()
            if tag != "equal"
        ]

    local = changes(current)
    edits = list(local)
    for a, b, replacement in changes(desired):
        if (a, b, replacement) in local:
            continue
        for start, stop, _ in local:
            if (
                max(a, start) < min(b, stop)
                or a == b == start == stop
                or a < start == stop < b
                or start < a == b < stop
            ):
                raise ValueError(f"第 {max(a, start) + 1} 行附近有冲突，保留工作区内容")
        edits.append((a, b, replacement))
    for start, stop, lines in sorted(edits, reverse=True):
        source[start:stop] = lines
    if any(not line.endswith(("\r", "\n")) for line in source[:-1]):
        raise ValueError("合并会连在同一行，请手动处理")
    return "".join(source).encode("utf-8")


def plan_restore(target, backups, current, *, legacy_review=False):
    """对每次版本变化逆序求逆，保留相邻工具之间插入的人工修改。"""
    proposed = current
    for backup in reversed(backups):
        backup = Path(backup)
        before = read_snapshot(backup, target=target)
        if backup.suffix == ".bak" and before == b"" and not backup.name.endswith(".empty.bak"):
            raise ValueError("旧空备份无法区分新建文件和原有空文件")
        if backup.suffix == ".bak" and not any(backup.with_suffix(ext).exists() for ext in (".after.bak", ".deleted")):
            if not legacy_review:
                raise ValueError("缺少编辑后快照，无法安全还原")
            # 旧版只有前置备份。仅允许经用户预览并确认的当前文件。
            proposed = before
            continue
        after = read_snapshot(backup, True, target)
        proposed = _merge(after, proposed, before)
    return proposed


def continuous_history(target, backups):
    """局部撤销只允许首尾之间没有夹杂外部改动的版本链。"""
    if len(backups) < 2:
        return True
    previous = None
    for index, backup in enumerate(backups):
        if backup.suffix == ".dfx":
            record = manifest(backup, target)
            before, after = ((record[key] or {}).get("sha256") for key in ("before", "after"))
        else:
            try:
                old, new = read_snapshot(backup), read_snapshot(backup, True)
            except FileNotFoundError:
                return False
            before = digest(old) if old is not None else None
            after = digest(new) if new is not None else None
        if index and previous != before:
            return False
        previous = after
    return True


def backup_info(path):
    path = Path(path)
    if path.suffix in (".dfx", ".pin"):
        image = manifest(path)["before"]
        return (image["size"] if image else 0), image is None
    size = path.stat().st_size
    if not size and not path.name.endswith((".created.bak", ".empty.bak")):
        raise ValueError("旧空备份无法确认原文件是否存在")
    return size, path.name.endswith(".created.bak")


def fingerprint(data):
    return digest(data) if data is not None else "absent"


def review_change(target, backups):
    """审阅与提交使用同一份合并逻辑。只把摘要带回 UI。"""
    target = Path(target)
    current = current_bytes(target, file_state(target))
    desired = plan_restore(target, backups, current, legacy_review=True)
    return fingerprint(current), fingerprint(desired)


def _main(argv=None):
    """会话索引丢失时仍能离线列出、校验和提取历史。绝不写回原路径。"""
    import argparse
    import sys
    from datetime import datetime

    from .app_paths import get_app_data_dir

    parser = argparse.ArgumentParser(description="离线检查 DriFox 编辑版本库")
    parser.add_argument("--root", type=Path, help="指定 backups/edits 目录")
    parser.add_argument("--file", type=Path, help="按原文件绝对路径筛选")
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("list", help="按时间列出版本")
    commands.add_parser("verify", help="校验每个版本的前后内容")
    export = commands.add_parser("export", help="将指定版本提取到全新文件")
    export.add_argument("version", help="列表中的完整版本 ID 或唯一前缀")
    export.add_argument("side", choices=["before", "after"])
    export.add_argument("output", type=Path)
    args = parser.parse_args(argv)
    root = args.root or get_app_data_dir() / "backups" / "edits"
    if not root.is_dir():
        parser.error("找不到编辑版本库")
    selected = args.file.resolve() if args.file else None
    entries = []
    errors = 0
    for pattern in ("*/*.dfx", ".pins/*.pin"):
        for path in root.glob(pattern):
            if args.action == "export" and not path.stem.startswith(args.version):
                continue
            try:
                record = manifest(path)
                if selected is not None and record["path"] != str(selected):
                    continue
                if args.action == "verify":
                    for after in (False, True):
                        read_snapshot(path, after)
                entries.append((record["created"], path, record["path"], record["tool"] or "redo"))
            except (OSError, ValueError, KeyError) as exc:
                print(f"{path}  {exc}", file=sys.stderr)
                errors += 1
    if args.action == "export":
        if len(entries) != 1 or errors:
            parser.error("请提供可唯一定位的有效版本 ID")
        _, path, original, _ = entries[0]
        if args.output.resolve() == Path(original):
            parser.error("请选择原路径以外的新文件，避免覆盖工作区")
        try:
            data = read_snapshot(path, args.side == "after")
            if data is None:
                parser.error("此版本中该文件不存在")
            atomic_restore(args.output.parent.resolve() / args.output.name, None, data, None, 0o600)
        except (OSError, ValueError) as exc:
            parser.error(str(exc))
    elif args.action == "list":
        for created, path, original, tool in sorted(entries):
            stamp = datetime.fromtimestamp(created / 1e9).isoformat(timespec="microseconds")
            print(stamp, path.stem, tool, original, sep="\t")
    else:
        print(f"通过 {len(entries)} 个版本，失败 {errors} 个版本")
    return int(bool(errors))


if __name__ == "__main__":
    raise SystemExit(_main())
