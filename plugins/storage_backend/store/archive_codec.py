# -*- coding: utf-8 -*-
"""会话归档文件编解码（jsonl + zstd，兼容旧 JSON 归档）。

新格式（``.jsonl.zst``）——一会话一文件：
- 第 1 行 header：会话元数据（除 ``messages`` 外的全部字段 + ``archive_schema`` /
  ``archived_by`` / ``archived_at``）
- 第 2 行起：每条消息一行

压缩用 PEP 784 ``compression.zstd`` 流式 API（与 ``serde.py`` 同级压缩级别），
每行 UTF-8 JSON，便于列表/恢复只读 header、坏行可跳过。

旧格式（``.json``）：整会话一个 JSON 文档（含 messages），只读兼容不再写入。
"""

from __future__ import annotations

from datetime import datetime
from itertools import chain
from pathlib import Path
from typing import Any, Dict, List

import orjson
from compression import zstd
from loguru import logger

from .serde import DEFAULT_COMPRESSION_LEVEL

ARCHIVE_SUFFIX = ".jsonl.zst"
LEGACY_SUFFIX = ".json"
ARCHIVE_SCHEMA = 2

# orjson 默认要求 str 键；旧 JSON 允许 int 键（json.dumps 会转字符串），保持兼容
_ORJSON_OPTIONS = orjson.OPT_SORT_KEYS | orjson.OPT_NON_STR_KEYS | orjson.OPT_APPEND_NEWLINE


def archive_paths(directory: Path) -> List[Path]:
    """列出目录内两种后缀的归档文件（新格式 + 旧 JSON）。目录不存在返回空。"""
    if not directory.exists():
        return []
    files: List[Path] = []
    for pattern in (f"*{ARCHIVE_SUFFIX}", f"*{LEGACY_SUFFIX}"):
        files.extend(directory.glob(pattern))
    return files


def archive_stem(path: Path) -> str:
    """归档文件名去掉后缀的主干（兼容新/旧两种后缀），用于缺 title 时的兜底。"""
    name = path.name
    if name.endswith(ARCHIVE_SUFFIX):
        return name[: -len(ARCHIVE_SUFFIX)]
    if name.endswith(LEGACY_SUFFIX):
        return name[: -len(LEGACY_SUFFIX)]
    return path.stem


def write_session_archive(
    path: Path,
    session: Dict[str, Any],
    *,
    archived_by: str = "manual",
    archived_at: str | None = None,
) -> None:
    """把会话写为 ``.jsonl.zst``：header 行 + 每条消息一行。异常向上抛，由调用方记日志。"""
    from ..dependencies import base_resources

    payload = base_resources.serialize_for_json(dict(session))
    if not isinstance(payload, dict):
        raise ValueError("归档含无法序列化的数据")
    messages = payload.pop("messages", None)
    if not isinstance(messages, list) or not all(isinstance(item, dict) for item in messages):
        raise ValueError("归档消息格式不完整")

    header: Dict[str, Any] = dict(payload)
    header["archive_schema"] = ARCHIVE_SCHEMA
    header["archived_by"] = str(archived_by or "manual")
    header["archived_at"] = archived_at or datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    header["messages"] = []
    header["archive_message_rows"] = len(messages)

    compressor = zstd.ZstdCompressor(level=DEFAULT_COMPRESSION_LEVEL)
    with open(path, "wb") as f:
        # zstd 通常会积攒多条消息才输出一块数据。
        for row in chain((header,), messages):
            if chunk := compressor.compress(orjson.dumps(row, option=_ORJSON_OPTIONS)):
                f.write(chunk)
                del chunk  # 下一条大消息编码时不再持有前一块压缩数据。
        f.write(compressor.flush())


def _read_legacy(path: Path) -> Dict[str, Any]:
    with open(path, "rb") as f:
        data = orjson.loads(f.read())
    if not isinstance(data, dict):
        raise ValueError(f"不是合法的归档 JSON 对象: {path}")
    return data


def read_archive_header(path: Path) -> Dict[str, Any]:
    """读取归档文件元数据。

    新格式只解压第一行（stream 逐行读，读到 header 即止）；旧 ``.json`` 读整个
    文件（返回的 dict 仍含 ``messages``，调用方自行处理）。
    """
    if not str(path).endswith(ARCHIVE_SUFFIX):
        return _read_legacy(path)
    with zstd.open(path, "rb") as f:
        line = f.readline()
    if not line:
        raise ValueError(f"归档文件为空: {path}")
    data = orjson.loads(line)
    if not isinstance(data, dict):
        raise ValueError(f"归档 header 不是 JSON 对象: {path}")
    return data


def read_session_archive(path: Path, *, strict: bool = False) -> Dict[str, Any]:
    """读取完整会话（header + messages）；旧 ``.json`` 返回原 JSON dict。"""
    if not str(path).endswith(ARCHIVE_SUFFIX):
        return _read_legacy(path)

    header: Dict[str, Any] | None = None
    messages: List[Any] = []
    with zstd.open(path, "rb") as f:
        for number, line in enumerate(f, 1):
            # 本地写出的对象行可带换行直接解码，避免为大工具结果再复制整行。
            # 其它写法沿用原有空白清理，兼容旧归档和手动修复过的文件。
            if not (line.startswith(b"{") and line.endswith(b"}\n")):
                line = line.strip()
                if not line:
                    continue
            try:
                obj = orjson.loads(line)
            except Exception as e:  # noqa: BLE001 - 坏行跳过，不毁整份归档
                if strict:
                    raise ValueError(f"归档第 {number} 行损坏，保留原文件") from e
                logger.warning(f"[ArchiveCodec] 跳过坏行 {path}: {e}")
                continue
            finally:
                del line  # 在解压下一行前先释放本行字节串。
            if header is None:
                if not isinstance(obj, dict):
                    raise ValueError(f"归档 header 不是 JSON 对象: {path}")
                if strict and ("archive_schema" not in obj or obj.get("messages") != []):
                    raise ValueError("归档文件头缺失或格式错误")
                header = obj
                continue
            if strict and not isinstance(obj, dict):
                raise ValueError(f"归档第 {number} 行不是消息对象")
            messages.append(obj)
    if header is None:
        raise ValueError(f"归档文件为空: {path}")
    if strict and header.get("archive_message_rows", len(messages)) != len(messages):
        raise ValueError("归档消息数与文件头不一致，保留原文件")
    header["messages"] = messages
    return header
