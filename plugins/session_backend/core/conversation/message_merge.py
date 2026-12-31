# plugins/session_backend/core/conversation/message_merge.py
"""worker 消息快照合并（纯函数，UI 主窗口与后台会话 runner 共用）。

worker 运行期间持有一份会话副本。期间 UI 线程 / 后台可能追加插话、可靠投递或
hook 注入；收尾 / 工具迭代落盘时用本模块把 worker 快照与当前 session.messages
合并：
  - 有稳定 ID（``_delivery_id`` / ``_turn_id``）的消息按 ID 匹配去重；
  - 无 ID 的历史消息按字典指纹按次消费匹配；
  - 并发追加的用户消息、可靠内部投递与更新的 ``_partial`` 占位必须保留。
"""

from __future__ import annotations

from collections import deque
from typing import Any, Dict, List

import orjson

from .message_content import _is_hook_injected_team_mail, _is_hook_message, user_turn_id


def _worker_has_reply_after_latest_user(messages: List[Dict[str, Any]]) -> bool:
    """判断 worker 快照是否已包含最新可见用户轮次的 assistant 消息。"""
    for message in reversed(messages):
        if not isinstance(message, dict):
            continue
        role = message.get("role")
        if role == "assistant":
            return True
        if role == "user" and (not _is_hook_message(message) or _is_hook_injected_team_mail(message)):
            return False
    return False


def max_message_ts_ms(messages: List[Dict], window: int = 8) -> int:
    """取消息列表尾部若干条的最大毫秒时间戳（0 = 无法判定）。

    用途：压缩守卫的时间线判据。旧 worker 的延迟全量快照，其尾部消息
    必然是清空**之前**产生的，故尾窗最大 ts_ms < 清空切断点；清空后新
    worker 的最新消息必然 ≥ 切断点。取尾窗而非只看最后一条，是因为收尾
    阶段可能追加无 ts_ms 的合成消息（错误提示 / hook 注入）。
    """
    best = 0
    for msg in messages[-window:]:
        if not isinstance(msg, dict):
            continue
        ts = msg.get("ts_ms")
        if isinstance(ts, int) and ts > best:
            best = ts
    return best


def worker_message_key(message: Dict[str, Any]):
    """返回可跨 worker 快照匹配的消息键。

    worker 运行期间会持有一份会话副本。UI 线程可能同时追加插话或内部
    投递，收尾时不能再用整表覆盖真实会话。用户轮次和可靠投递都有稳定
    ID，老消息没有 ID 时用时间戳和正文作有限兜底。
    """
    if not isinstance(message, dict):
        return None
    delivery_id = message.get("_delivery_id")
    if delivery_id:
        return ("delivery", str(delivery_id))
    turn_id = user_turn_id(message)
    if turn_id:
        return ("turn", turn_id)
    # 旧历史消息没有稳定身份。正文和时间戳不能作为唯一键，同一句话
    # 可以合法发送多次，而且旧消息常常没有 ts_ms。调用方会用字典指纹
    # 消费已存在的同一条，剩余项一律保留。
    return None


_Fingerprint = bytes | str | tuple[str | None, str | None, bytes]


def worker_message_fingerprint(message: Dict[str, Any]) -> _Fingerprint:
    """无稳定 ID 的消息忽略前台补写的身份、耗时和规范化补入的空参数。"""
    role = message.get("role")
    comparable = dict(message)
    if role in ("assistant", "user"):
        comparable.pop("_identity", None)
        if role == "assistant":
            comparable.pop("elapsed", None)
        elif comparable.get("params") == {}:
            comparable.pop("params", None)
    # 字符串不可变，可直接比较原文，不必为每条历史回复和推理再分配 UTF-8 副本。
    # SQLite 重载后 str 子类会变回原生 str。绕开插件自定义的显示转换和哈希。
    content = str.__str__(comparable.pop("content")) if isinstance(comparable.get("content"), str) else None
    reasoning = (
        str.__str__(comparable.pop("reasoning_content"))
        if isinstance(comparable.get("reasoning_content"), str)
        else None
    )
    try:
        extra = orjson.dumps(comparable, option=orjson.OPT_SORT_KEYS)
    except TypeError:
        # 插件的非 JSON 元数据也要遵守同样的字段过滤规则。
        return repr((content, reasoning, comparable))
    return (content, reasoning, extra) if content is not None or reasoning is not None else extra


def merge_worker_messages(
    worker_messages: List[Dict[str, Any]], current_messages: List[Dict[str, Any]] | None
) -> List[Dict[str, Any]]:
    """合并 worker 快照与快照期间已写入会话的消息。

    worker 快照负责本轮 assistant / tool 结果。并发期间新增的用户消息、
    可靠内部投递和未消费插话必须保留。带 _partial 的旧流式占位仅在
    worker 没有更新到更晚 assistant 结果时保留。

    匹配到同一条助手或用户消息时，保留会话侧已记录的身份，补回助手缺失的
    整轮耗时，避免续轮或后台落盘覆盖历史页脚。
    """
    merged = list(worker_messages or ())
    current = list(current_messages or ())
    if not merged or not current:
        return merged or current

    # 已有稳定 ID 的消息只走索引，不能把图片附件再序列化进无 ID 消息的错位表。
    keyed: dict[tuple[str, str], int | None] = {}
    candidates = []
    for index, message in enumerate(merged):
        if (key := worker_message_key(message)) is not None:
            keyed[key] = index
        elif isinstance(message, dict) and (message.get("role") in ("user", "assistant") or message.get("_partial")):
            candidates.append(index)

    remaining = iter(candidates)
    skipped: dict[_Fingerprint, int | deque[int]] = {}

    def find_slot(target: _Fingerprint) -> int | None:
        # 顺序一致时不计算长文本哈希。错位时按出现顺序逐个消费相同的消息。
        if skipped and (slots := skipped.get(target)) is not None:
            if isinstance(slots, int):
                del skipped[target]
                return slots
            index = slots.popleft()
            if not slots:
                del skipped[target]
            return index
        for index in remaining:
            fingerprint = worker_message_fingerprint(merged[index])
            if fingerprint == target:
                return index
            # orjson 短结果也可能持有数 KiB 缓冲区，仅在需要驻留时复制。
            previous = skipped.get(fingerprint)
            if previous is None:
                if isinstance(fingerprint, bytes):
                    fingerprint = memoryview(fingerprint).tobytes()
                elif isinstance(fingerprint, tuple):
                    fingerprint = (fingerprint[0], fingerprint[1], memoryview(fingerprint[2]).tobytes())
                skipped[fingerprint] = index
            elif isinstance(previous, int):
                skipped[fingerprint] = deque((previous, index))
            else:
                previous.append(index)
        return None

    incoming_max_ts = max_message_ts_ms(merged)
    worker_has_reply = _worker_has_reply_after_latest_user(merged)

    for message in current:
        if not isinstance(message, dict):
            continue
        key = worker_message_key(message)
        if key is not None and key in keyed:
            index = keyed[key]
            if index is None:  # 本次合并已追加的并发输入
                continue
            # 答复可能在工作线程取得消息副本后才确认。保持回执单向推进，不修改 worker 原件。
            mail = message.get("_subagent_mail")
            if isinstance(mail, dict):
                received = merged[index].get("_subagent_mail")
                if not isinstance(received, dict):
                    merged[index] = {**merged[index], "_subagent_mail": {**mail, "pending": False}}
                elif mail.get("answered") and not received.get("answered"):
                    merged[index] = {**merged[index], "_subagent_mail": {**received, "answered": True}}
            # 插话确认以 worker 正文为准，只补回窗口记录的发送者，不能带回 pending 标记。
            if key[0] == "turn" and (identity := message.get("_identity")):
                if not merged[index].get("_identity"):
                    merged[index] = {**merged[index], "_identity": identity}
            continue

        role = message.get("role")
        if role not in ("user", "assistant") and not message.get("_partial"):
            continue
        matched_index = find_slot(worker_message_fingerprint(message)) if key is None else None
        if matched_index is not None:
            # 没有稳定 ID 的历史消息按出现次数匹配。这样两条正文相同
            # 的独立用户消息不会因为同一个 fallback key 被吞掉。
            is_assistant = role == "assistant"
            if is_assistant or (role == "user" and message.get("_identity")):
                matched = merged[matched_index]
                meta = {}
                elapsed = message.get("elapsed") if is_assistant else None
                if elapsed is not None and matched.get("elapsed") is None:
                    meta["elapsed"] = elapsed
                identity = message.get("_identity")
                if identity and identity != matched.get("_identity"):
                    meta["_identity"] = identity
                if meta:
                    # 不就地改 worker 线程持有的快照 dict。
                    merged[matched_index] = {**matched, **meta}
            continue

        keep = False
        if role == "user":
            # 这些消息可能在 worker 启动后才进入真实会话。
            # 没有稳定 ID 的旧用户消息也必须保留，宁可在旧元数据被改写
            # 时出现一次重复，也不能把真实输入静默丢掉。
            keep = True
        elif message.get("_partial"):
            # worker 已提交当前用户轮次的 assistant/tool 轮次时，用该快照替换
            # 期间写入的 partial。否则只保留时间上晚于 worker 快照的 partial。
            ts_ms = message.get("ts_ms")
            keep = not worker_has_reply and isinstance(ts_ms, int) and ts_ms > incoming_max_ts

        if not keep:
            continue
        merged.append(message)
        if key is not None:
            keyed[key] = None

    return merged
