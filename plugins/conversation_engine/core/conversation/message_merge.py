# plugins/conversation_engine/core/conversation/message_merge.py
"""worker 消息快照合并（纯函数，UI 主窗口与后台会话 runner 共用）。

worker 运行期间持有一份会话副本。期间 UI 线程 / 后台可能追加插话、可靠投递或
hook 注入；收尾 / 工具迭代落盘时用本模块把 worker 快照与当前 session.messages
合并：
  - 有稳定 ID（``_delivery_id`` / ``_turn_id``）的消息按 ID 匹配去重；
  - 无 ID 的历史消息按字典指纹按次消费匹配；
  - 并发追加的用户消息、可靠内部投递与更新的 ``_partial`` 占位必须保留。
"""

from __future__ import annotations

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


def _is_internal_hook(message: Dict[str, Any]) -> bool:
    return message.get("role") == "user" and bool(message.get("_hook_event")) and _is_hook_message(message)


def worker_message_fingerprint(message: Dict[str, Any]):
    """为没有稳定 ID 的消息生成可比较指纹。

    前台会补写助手耗时，以及助手和内部钩子的身份。切到后台后 worker
    快照可能没有这些字段，匹配时忽略，合并时再保留会话侧的值。
    """
    try:
        # ChatSession.normalize_message 会为普通 user 补上 params={}，
        # worker 快照可能没有该键。比较时只忽略这个规范化无关差异。
        comparable = dict(message)
        if comparable.get("role") == "user" and comparable.get("params") == {}:
            comparable.pop("params", None)
        if comparable.get("role") == "assistant":
            comparable.pop("elapsed", None)
        if comparable.get("role") == "assistant" or _is_internal_hook(comparable):
            comparable.pop("_identity", None)
        return orjson.dumps(comparable, option=orjson.OPT_SORT_KEYS)
    except Exception:
        return repr(message)


def merge_worker_messages(
    worker_messages: List[Dict[str, Any]], current_messages: List[Dict[str, Any]]
) -> List[Dict[str, Any]]:
    """合并 worker 快照与快照期间已写入会话的消息。

    worker 快照负责本轮 assistant / tool 结果。并发期间新增的用户消息、
    可靠内部投递和未消费插话必须保留。带 _partial 的旧流式占位仅在
    worker 没有更新到更晚 assistant 结果时保留。

    匹配到同一条助手或内部钩子消息时，保留会话侧已记录的身份，补回助手缺失的
    整轮耗时，避免续轮或后台落盘覆盖历史页脚。
    """
    incoming = list(worker_messages or [])
    current = list(current_messages or [])
    if not incoming:
        return current

    if not current:
        return incoming

    incoming_keys = {}
    incoming_slots: dict[Any, list[int]] = {}
    # 倒序压栈，重复 ID 仍取最后一项，重复指纹则按原顺序逐个消费。
    # 普通工具结果和系统消息不会补写元数据或追加，避免为大段输出常驻一份 JSON。
    for index in range(len(incoming) - 1, -1, -1):
        message = incoming[index]
        if not isinstance(message, dict):
            continue
        if (key := worker_message_key(message)) is not None:
            incoming_keys.setdefault(key, index)
        if message.get("role") in ("user", "assistant") or message.get("_partial"):
            fingerprint = worker_message_fingerprint(message)
            if isinstance(fingerprint, bytes):
                # orjson 的短结果也可能持有数 KiB 的编码缓冲区。索引仅保留精确长度的副本，
                # 查找时的临时指纹仍直接比较，序列化失败的 repr 字符串保持原样。
                fingerprint = memoryview(fingerprint).tobytes()
            incoming_slots.setdefault(fingerprint, []).append(index)
    incoming_max_ts = max_message_ts_ms(incoming)
    worker_has_reply = _worker_has_reply_after_latest_user(incoming)
    merged = list(incoming)
    appended_keys = set(incoming_keys)

    for message in current:
        if not isinstance(message, dict):
            continue
        key = worker_message_key(message)
        if key is not None and key in appended_keys:
            # 答复可能在工作线程取得消息副本后才确认。保持回执单向推进，不修改 worker 原件。
            mail = message.get("_subagent_mail")
            if isinstance(mail, dict) and key in incoming_keys:
                index = incoming_keys[key]
                received = merged[index].get("_subagent_mail")
                if not isinstance(received, dict):
                    merged[index] = {**merged[index], "_subagent_mail": {**mail, "pending": False}}
                elif mail.get("answered") and not received.get("answered"):
                    merged[index] = {**merged[index], "_subagent_mail": {**received, "answered": True}}
            # worker 已消费的预写入插话会以同一 _turn_id 回传。以 worker
            # 版本替换 pending 标记，避免重复且清除临时状态。
            continue

        role = message.get("role")
        if role not in ("user", "assistant") and not message.get("_partial"):
            continue
        slots = incoming_slots.get(worker_message_fingerprint(message))
        if slots:
            # 没有稳定 ID 的历史消息按出现次数匹配。这样两条正文相同
            # 的独立用户消息不会因为同一个 fallback key 被吞掉。
            matched_index = slots.pop()
            is_assistant = role == "assistant"
            if is_assistant or _is_internal_hook(message):
                matched = incoming[matched_index]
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
        if key is not None and key in appended_keys:
            continue
        merged.append(message)
        if key is not None:
            appended_keys.add(key)

    return merged
