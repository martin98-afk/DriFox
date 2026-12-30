# -*- coding: utf-8 -*-
"""
压缩 JSON 序列化层 (PEP 784 zstd)

提供透明的双向序列化能力，自动处理：
- 新数据：zstd 压缩 + 格式魔数
- 旧数据：无魔数原始 JSON（向后兼容）

设计要点：
- 4-byte magic + 1-byte version + payload 格式
- 解压失败时自动 fallback 到原始 JSON 解析（最大限度向后兼容）
- 3.14+ 强制使用 compression.zstd，无降级路径（项目已锁定 Python 3.14）

PEP 784 zstd API 注意：
- ZstdCompressor 是 streaming API，每次压缩需要：
  1. set_pledged_input_size(len(data))
  2. compress(data) → 部分输出
  3. flush() → frame 结束标记 + 剩余输出
- ZstdDecompressor.decompress() 接受完整 frame，一次性返回完整数据
"""

from __future__ import annotations

import json
import os
from compression import zstd  # PEP 784, Python 3.14+
from threading import local
from typing import Any

import orjson

# [SERDE-FIX] orjson 兑现快赢前的应急兑底：DRIFOX_SERDE_STDLIB=1 时走 stdlib
# json（慢但稳）。背景：orjson.loads 在 CPython 3.14.x 的 SIGSEGV 社区案例
# （orjson 3.11.9 + Py3.14.2 已实测一起原生崩，root-cause RC-1），换 stdlib 后
# 社区报告消除。默认关：orjson 快路径仍是主路径，供独占复测对照。
_STDLIB_FALLBACK = os.environ.get("DRIFOX_SERDE_STDLIB", "").strip().lower() in (
    "1", "true", "on", "yes",
)


def _json_loads(raw: bytes) -> Any:
    """orjson 快路径；DRIFOX_SERDE_STDLIB=1 时走 stdlib（注意 stdlib 不收 bytes）。"""
    if _STDLIB_FALLBACK:
        return json.loads(raw.decode("utf-8"))
    return orjson.loads(raw)

# 格式魔数常量
_MAGIC_ZSTD = b"ZSTD"  # 新版 zstd 压缩数据
_MAGIC_JSON = b"JSON"  # 新版未压缩 JSON（预留，暂未启用写入路径）
_VERSION_V1 = b"\x01"  # 协议版本号（当前为 1）

# 当前写入使用的压缩级别（zstd 1-22）
# 3 是 sweet spot：压缩速度比 gzip 快 3-5 倍，压缩率相当
DEFAULT_COMPRESSION_LEVEL = 3

# 常规消息每线程只保留一个工作区。大附件和归档级别走独立实例，避免长期占用大块内存。
_MAX_REUSE_BYTES = 128 * 1024
_compression_state = local()


def _zstd_compress(raw: bytes, level: int = DEFAULT_COMPRESSION_LEVEL) -> bytes:
    """
    zstd 压缩（PEP 784 streaming API 封装）

    Args:
        raw: 原始字节
        level: 压缩级别（默认 DEFAULT_COMPRESSION_LEVEL；存量重压缩可传 19）

    Returns:
        完整 zstd frame 字节流
    """
    reuse = type(level) is int and level == DEFAULT_COMPRESSION_LEVEL and len(raw) <= _MAX_REUSE_BYTES
    # 取出后只在完整帧结束时归还。异常或重入不能把半帧带到下一条消息。
    compressor = vars(_compression_state).pop("encoder", None) if reuse else None
    if compressor is None:
        compressor = zstd.ZstdCompressor(level=level)
    compressor.set_pledged_input_size(len(raw))
    frame = compressor.compress(raw) + compressor.flush()
    if reuse:
        _compression_state.encoder = compressor
    return frame


def _zstd_decompress(payload: bytes | memoryview) -> bytes:
    """
    zstd 解压（PEP 784 streaming API 封装）

    Args:
        payload: 完整 zstd frame 字节流

    Returns:
        原始字节
    """
    decompressor = zstd.ZstdDecompressor()
    return decompressor.decompress(payload)


def serialize(data, level: int = DEFAULT_COMPRESSION_LEVEL) -> bytes:
    """
    序列化数据为带格式魔数的字节流

    流程：orjson.dumps（SORT_KEYS）→ bytes → zstd.compress → magic + version + payload

    使用 orjson.OPT_SORT_KEYS 排序键名，提升 zstd 压缩率（确定性键序 → 更多模式匹配）。

    Args:
        data: 任意可 JSON 序列化的对象（dict / list / str / int / None 等）
        level: zstd 压缩级别（默认 3；存量重压缩可传 19）

    Returns:
        bytes: 可直接存进 SQLite 的字节流
    """
    raw = orjson.dumps(data, option=orjson.OPT_SORT_KEYS)
    compressed = _zstd_compress(raw, level)
    return _MAGIC_ZSTD + _VERSION_V1 + compressed


def deserialize(data) -> Any:
    """
    反序列化字节流为 Python 对象

    透明支持三种格式：
    - ZSTD + version（新压缩数据）
    - JSON + version（预留，新未压缩数据）
    - 原始 JSON（无 magic，旧数据，向后兼容）

    Args:
        data: SQLite 返回的 bytes / str / None

    Returns:
        反序列化后的 Python 对象；data 为 None / 空时返回 None
    """
    if data is None:
        return None
    if isinstance(data, str):
        data = data.encode("utf-8")
    if not data:
        return None

    # 格式 A：新版 zstd 压缩
    if data.startswith(_MAGIC_ZSTD):
        version = data[4:5]
        if version != _VERSION_V1:
            raise ValueError(
                f"[serde] Unsupported zstd payload version: {version!r} "
                f"(expected {_VERSION_V1!r})"
            )
        # 大消息直接借用 SQLite 返回的不可变字节，避免解压时同时持有两份压缩正文。
        # 短消息的切片比构建视图更便宜，可变输入也保留原来的复制语义。
        payload = memoryview(data)[5:] if type(data) is bytes and len(data) >= 4096 else data[5:]
        raw = _zstd_decompress(payload)
        return _json_loads(raw)

    # 格式 B：新版未压缩 JSON（预留）
    if data.startswith(_MAGIC_JSON):
        version = data[4:5]
        if version != _VERSION_V1:
            raise ValueError(
                f"[serde] Unsupported JSON payload version: {version!r} "
                f"(expected {_VERSION_V1!r})"
            )
        payload = data[5:]
        return _json_loads(payload)

    # 格式 C：旧数据（无 magic，直接解析，最大限度向后兼容）
    return _json_loads(data)




