"""可选本地句向量。正文只在本机编码，缓存限于最近的段，按内容指纹失效。"""

import os
import threading
from collections import OrderedDict

from loguru import logger

_cache = OrderedDict()
_lock = threading.Lock()
_building = set()


def configured():
    return os.environ.get("DRIFOX_MEMORY_ENCODER", "").strip()


def _build(key, path, texts, encode):
    try:
        # 分块计算并发布完整批次，索引键含所有来源指纹。
        matrix = encode(path, texts)
        if matrix is None:
            return
        with _lock:
            _cache[key] = matrix
            if len(_cache) > 48:
                _cache.popitem(last=False)
    except Exception as exc:
        logger.debug(f"[记忆] 本地向量不可用 {type(exc).__name__}")
    finally:
        with _lock:
            _building.discard(key)


def scores(query, rows, auto):
    path = configured()
    if not path or not rows:
        return {}
    try:
        from app.plugins.sdk import local_sentence_vectors

        vector = None
        result = {}
        for i in range(0, min(len(rows), 512), 32):
            group = rows[i : i + 32]
            key = path, tuple(r.key for r in group)
            with _lock:
                matrix = _cache.get(key)
                if matrix is None:
                    if key in _building or (auto and len(_building) >= 2):
                        continue
                    _building.add(key)
            if matrix is None:
                args = (key, path, [r.text[:512] for r in group], local_sentence_vectors)
                if auto:
                    # 冷启动时先用词法检索，避免在消息钩子里同步载入模型。
                    try:
                        threading.Thread(target=_build, args=args, daemon=True, name="memory-vectors").start()
                    except RuntimeError:
                        with _lock:
                            _building.discard(key)
                        raise
                    continue
                _build(*args)
                with _lock:
                    matrix = _cache.get(key)
                if matrix is None:
                    continue
            if vector is None:
                encoded = local_sentence_vectors(path, [query])
                if encoded is None:
                    return {}
                vector = encoded[0]
            for row, similarity in zip(group, matrix @ vector):
                if similarity >= (0.72 if auto else 0.60):
                    result[row.key] = float(similarity)
        return result
    except Exception as exc:
        logger.debug(f"[记忆] 跳过向量召回 {type(exc).__name__}")
        return {}
