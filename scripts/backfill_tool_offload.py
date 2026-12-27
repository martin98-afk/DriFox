#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""存量超阈值工具结果回填落盘 —— 默认 dry-run（只统计，不写库）。

背景：tool_prune 自 P0-1 起只在 ingest 生效（send/ui 不再裁剪历史），
未定稿的老会话超长 tool 结果会原样进入请求。一次性回填落盘可让它们
变成 <persisted-output> 引用，但会改写历史 → 前缀缓存全废一次，
**必须先看 dry-run 数字由用户拍板**。

判定条件（与 ToolResultPersister.process 单结果分支一致）：
  role == "tool"
  ∧ len(content) > single_threshold（默认 50000）
  ∧ name not in SKIP_TOOLS
  ∧ 内容不以 <persisted-output> 开头
  ∧ 不是命令失败结果（success=False 且 content 以 "Command exited with code " 开头）

用法：
  python scripts/backfill_tool_offload.py                       # dry-run，人类可读
  python scripts/backfill_tool_offload.py --json                # dry-run，机器可读
  python scripts/backfill_tool_offload.py --single-threshold 50000 --top 10

安全：`--apply` 存在但**不会写库**（本脚本只做 dry-run，写入逻辑需另开任务并二次确认）。
退出码：0 = dry-run 完成；2 = 拒绝执行 --apply；3 = 库不可用。
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

DEFAULT_DB = PROJECT_ROOT / ".drifox" / "sessions.db"
PERSISTED_PREFIX = "<persisted-output>"

def _load_persister():
    from plugins.tool_runtime.execution.tool_result_persister import ToolResultPersister

    return ToolResultPersister

def _skip_tools() -> frozenset:
    try:
        from plugins.conversation_engine.core.context.config import offload_skip_tools

        return frozenset(offload_skip_tools())
    except Exception:
        return frozenset({"question", "todowrite", "todoread", "manage_skill", "mcp_manage", "skill"})

def _is_command_failure(msg: dict) -> bool:
    if msg.get("success") is not False:
        return False
    content = msg.get("content")
    return isinstance(content, str) and content.removeprefix("[Error] ").startswith("Command exited with code ")

def _estimate_tokens(text: str) -> int:
    try:
        from plugins.foundation.infra.token_estimator import estimate_tokens

        return int(estimate_tokens(text))
    except Exception:
        return max(1, len(text) // 2)

def _candidates(messages: list, threshold: int, skip: frozenset) -> list[dict]:
    out = []
    for idx, msg in enumerate(messages):
        if not isinstance(msg, dict) or msg.get("role") != "tool":
            continue
        content = msg.get("content")
        if not isinstance(content, str) or len(content) <= threshold:
            continue
        if msg.get("name") in skip:
            continue
        if content.lstrip().startswith(PERSISTED_PREFIX):
            continue
        if _is_command_failure(msg):
            continue
        out.append({"idx": idx, "name": msg.get("name", ""), "chars": len(content), "content": content})
    return out

def _preview_block(persister_cls, original_len: int, file_path: str, text: str) -> str:
    """用真实渲染方法估算落盘后的替换块（纯字符串，无副作用）。"""
    try:
        inst = persister_cls.__new__(persister_cls)
        return inst._render_persisted_block(original_len, file_path, text)
    except Exception:
        return PERSISTED_PREFIX + "\n" + text[:2000] + "\n" + PERSISTED_PREFIX.replace("<", "</")

def run(db_path: Path, threshold: int, top: int = 5) -> dict:
    from plugins.session_storage.store.serde import deserialize

    persister_cls = _load_persister()
    skip = _skip_tools()
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=5)
    try:
        rows = conn.execute("SELECT session_id, messages FROM sessions").fetchall()
    finally:
        conn.close()

    total_candidates = 0
    total_before = 0
    total_after = 0
    before_tokens = 0
    after_tokens = 0
    per_session: list[dict] = []
    for sid, blob in rows:
        try:
            msgs = deserialize(blob) or []
        except Exception:
            continue
        hits = _candidates(msgs, threshold, skip)
        if not hits:
            continue
        before = sum(h["chars"] for h in hits)
        after = 0
        for h in hits:
            before_tokens += _estimate_tokens(h["content"])
            placeholder = f"<app_data>/projects/{sid}/tool-results/<sha>.txt"
            block = _preview_block(persister_cls, h["chars"], placeholder, h["content"])
            after += len(block)
            after_tokens += _estimate_tokens(block)
            h.pop("content", None)
        total_candidates += len(hits)
        total_before += before
        total_after += after
        per_session.append(
            {
                "session_id": sid,
                "count": len(hits),
                "chars_before": before,
                "chars_after": after,
                "top": sorted(hits, key=lambda h: h["chars"], reverse=True)[:3],
            }
        )

    saved_chars = total_before - total_after
    saved_tokens = max(0, before_tokens - after_tokens)

    per_session.sort(key=lambda s: s["chars_before"], reverse=True)
    return {
        "db": str(db_path),
        "single_threshold": threshold,
        "skip_tools": sorted(skip),
        "candidates": total_candidates,
        "sessions_with_candidates": len(per_session),
        "chars_before": total_before,
        "chars_after": total_after,
        "saved_chars": saved_chars,
        "saved_tokens_est": saved_tokens,
        "top_sessions": per_session[:top],
    }

def main() -> int:
    ap = argparse.ArgumentParser(description="存量超阈值工具结果回填 dry-run（不写库）")
    ap.add_argument("--db", default=str(DEFAULT_DB), help="sessions.db 路径（只读打开）")
    ap.add_argument("--single-threshold", type=int, default=50_000, help="单结果落盘阈值（字符）")
    ap.add_argument("--top", type=int, default=5, help="明细条数")
    ap.add_argument("--json", action="store_true", help="只输出 JSON")
    ap.add_argument("--apply", action="store_true", help="（危险）真实回填——本脚本拒绝执行")
    args = ap.parse_args()

    if args.apply:
        print(
            "[拒绝] 本脚本只做 dry-run，不写库。真实回填会改写历史消息、一次性作废前缀缓存，"
            "须另开任务并在用户二次确认后实现。",
            file=sys.stderr,
        )
        return 2

    db_path = Path(args.db)
    if not db_path.exists():
        print(f"[错误] 库不存在: {db_path}", file=sys.stderr)
        return 3

    report = run(db_path, args.single_threshold, args.top)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0

    print("===== 存量回填 dry-run（未写库）=====")
    print(f"库: {report['db']}")
    print(f"阈值: >{report['single_threshold']} 字符")
    print(f"候选条数: {report['candidates']}（涉及会话 {report['sessions_with_candidates']} 个）")
    print(f"总字符: {report['chars_before']:,} → {report['chars_after']:,}，可省 {report['saved_chars']:,}")
    print(f"预计节省 token: 约 {report['saved_tokens_est']:,}")
    print("\nTop 会话（会话 id / 条数 / 字符数 / 最大单条）:")
    for s in report["top_sessions"]:
        biggest = s["top"][0] if s["top"] else {"name": "-", "chars": 0}
        print(
            f"  {s['session_id'][:12]:12s}  {s['count']:3d} 条  {s['chars_before']:>10,} 字符"
            f"  最大 {biggest['chars']:>9,}（{biggest['name']}）"
        )
    print("\n提示：真实回填会改写历史消息、作废这些会话的前缀缓存一次，须用户拍板后另开任务。")
    return 0

if __name__ == "__main__":
    sys.exit(main())
