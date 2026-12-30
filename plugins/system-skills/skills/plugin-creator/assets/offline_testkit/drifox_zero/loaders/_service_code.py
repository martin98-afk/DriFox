"""普通服务包的短时编译缓存。只保留纯源码产物，授权始终在执行前判定。"""

import ast
import hashlib
import sys
import threading
import time
import unicodedata
from pathlib import Path

from . import _ast_guard

MAX_BYTES = 1024 * 1024
_MAX_FILES = 16
MAX_BATCH_FILES = 64
_MAX_CHARS = 4 * 1024 * 1024
_TTL = 10.0
_cache = {}
_lock = threading.Lock()


def analyze(source: str, filename: str, optimize: int):
    """主解释器和编译解释器使用同一份树检查与编译，不执行模块。"""
    try:
        # Python 按 NFKC 规范化标识符。仅在原文已规范且不含 modules 时省去建树。
        if "modules" not in source and (source.isascii() or unicodedata.is_normalized("NFKC", source)):
            return (), compile(source, filename, "exec", dont_inherit=True, optimize=optimize), None
        tree = ast.parse(source, filename)
        writes, _ = _ast_guard._scan_module_tree(tree, set(), source, check_removals=True)
        code = compile(tree, filename, "exec", dont_inherit=True, optimize=optimize)
        return tuple(write.keys for write in writes), code, None
    except SyntaxError as exc:
        # 只传递定位信息，不保留异常栈和语法树。
        return (), None, (type(exc).__name__, exc.args)


def revision(raw: bytes) -> bytes:
    return hashlib.blake2b(raw, digest_size=16).digest()


def expire():
    now = time.monotonic()
    with _lock:
        # prepare 持锁按写入时间重新插到末尾，命中不续期，过期项只可能在队首。
        while _cache:
            path = next(iter(_cache))
            if _cache[path][2] > now:
                break
            del _cache[path]


def prepare(path: Path, source: str, *, compiler=None):
    """按实际解析的文本精确匹配。锁外编译，较早完成的版本也不能替代新文件。"""
    cacheable = 4096 <= len(source) <= MAX_BYTES
    if cacheable:
        with _lock:
            cached = _cache.get(path)
            if cached and cached[0] == source and cached[2] > time.monotonic():
                return cached[1]
    result = (compiler or analyze)(source, str(path), sys.flags.optimize)
    if cacheable:
        with _lock:
            _cache.pop(path, None)
            # 预编译可容纳更多小模块，源码总字符数维持原 16 × 256 Ki 上限。
            limit = MAX_BATCH_FILES if compiler is not None else _MAX_FILES
            size = len(source) + sum(len(text) for text, _, _ in _cache.values())
            while len(_cache) >= limit or size > _MAX_CHARS:
                size -= len(_cache.pop(next(iter(_cache)))[0])
            _cache[path] = source, result, time.monotonic() + _TTL
    return result


def checked_code(path, source, plugin):
    writes, code, error = prepare(path, source)
    if error:
        kind, args = error
        raise {"IndentationError": IndentationError, "TabError": TabError}.get(kind, SyntaxError)(*args)
    allowed = plugin.manifest.get("module_prefixes") or ()
    if any(_ast_guard._write_rejection_reason(keys, allowed, plugin.path) is not None for keys in writes):
        raise ImportError(f"服务组件不允许修改未声明的模块 {path.name}")
    return code
