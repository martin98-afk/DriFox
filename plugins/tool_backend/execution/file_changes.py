"""文件更改清单与子代理审查材料。"""

import difflib
from pathlib import Path

from loguru import logger

from ..dependencies import file_operation_recorder as versions
from .workspace import executor_for


def invoke(action, *args, **kwargs):
    if action in ("unique", "lines", "collect", "changes", "review"):
        return {
            "unique": deduplicate_operations,
            "lines": normalize_lines,
            "collect": collect_operations_for_round,
            "changes": compute_file_changes,
            "review": compute_review_task,
        }[action](*args, **kwargs)
    scope, *values = args
    executor = executor_for(scope)
    recorder = getattr(executor, "file_recorder", None)
    if action == "available":
        return recorder is not None
    if action == "calls" and recorder is None:
        return []
    if recorder is None:
        raise LookupError("当前工作区没有文件操作记录")
    if action == "calls":
        return collect_operations_for_round(recorder, *values)
    if action == "session":
        return recorder.get_all_operations_for_session(*values)
    if action == "rollback":
        return recorder.rollback_operations(*values, keep_backups=True)
    raise ValueError(f"未知文件变更操作 {action}")


def deduplicate_operations(operations: list) -> list:
    """
    对文件操作列表去重

    Args:
        operations: 文件操作列表

    Returns:
        去重后的列表
    """
    seen = set()
    unique_ops = []
    for op in operations:
        key = (op.get("id"), op.get("file_path"), op.get("call_id"))
        if key not in seen:
            seen.add(key)
            unique_ops.append(op)
    return unique_ops


def collect_operations_for_round(file_recorder, session_id: str, call_ids: list) -> list:
    """
    收集指定 round 的所有文件操作

    Args:
        file_recorder: 文件记录器
        session_id: 会话 ID
        call_ids: tool call ID 列表

    Returns:
        操作列表（已去重）
    """
    if callable(getattr(type(file_recorder), "get_operations_for_calls", None)):
        return deduplicate_operations(file_recorder.get_operations_for_calls(session_id, call_ids))
    operations = []
    for call_id in call_ids:
        ops = file_recorder.get_operations_for_preview(session_id, call_id)
        operations.extend(ops)
    return deduplicate_operations(operations)


def normalize_lines(content: str) -> list:
    """
    规范化文本行，确保每行都有换行符

    Args:
        content: 原始文本内容

    Returns:
        行列表
    """
    lines = content.splitlines(keepends=True)
    if lines and not lines[-1].endswith("\n"):
        lines[-1] += "\n"
    return lines


def _read_snapshots(ops):
    before = Path(ops[0]["backup_path"])
    last = Path(ops[-1]["backup_path"])
    target = Path(ops[-1]["file_path"])
    old = versions.read_snapshot(before, target=target)
    try:
        new = versions.read_snapshot(last, True, target)
    except FileNotFoundError:
        if last.suffix in (".dfx", ".pin"):
            raise
        new = target.read_bytes()
    return tuple(
        (data or b"").decode("utf-8", "replace").replace("\r\n", "\n").replace("\r", "\n") for data in (old, new)
    )


# _read_snapshots 已把 CRLF 和 CR 归一为 LF。其余分隔符与 str.splitlines 保持一致。
_LINE_BREAKS = "\n\v\f\x1c\x1d\x1e\x85\u2028\u2029"


def _line_count(text):
    if not text:
        return 0
    return sum(text.count(c) for c in _LINE_BREAKS if c in text) + (text[-1] not in _LINE_BREAKS)


def _change_counts(ops):
    """单文件比较完成即释放逐行索引，避免下一份快照加载时仍保留上一份。"""
    old, new = _read_snapshots(ops)
    if old == new:
        return 0, 0
    if not old or not new:
        return _line_count(new), _line_count(old)
    before, after = old.splitlines(True), new.splitlines(True)
    matcher = difflib.SequenceMatcher(None, before, after)
    same = sum(block.size for block in matcher.get_matching_blocks())
    return len(after) - same, len(before) - same


def compute_file_changes(operations: list) -> list:
    """按文件比较首个前置快照与末个后置快照，保留更改栏所需的操作范围。"""

    # 写入组在创建版本时已校验。桌面进程未必加载了执行工具，历史插件也可能已卸载。
    by_path = {}
    for op in operations:
        if op.get("file_path") and op.get("backup_path"):
            by_path.setdefault(op["file_path"], []).append(op)

    rows = []
    for path, ops in by_path.items():
        if all(isinstance(op.get("id"), int) for op in ops):
            ops.sort(key=lambda op: op["id"])
        try:
            additions, deletions = _change_counts(ops)
        except OSError, ValueError:
            continue
        if not additions and not deletions:
            continue
        rows.append({"path": path, "additions": additions, "deletions": deletions, "operations": ops})

    return rows


def _review_diff(row, limit):
    """仅保留审查可见的前缀，同时返回未截断字符数。"""
    if patch := row.get("inline_diff"):
        return patch[:limit], len(patch)
    if not (ops := row.get("operations")):
        return "", 0
    path = row["path"]
    old, new = _read_snapshots(ops)
    if old == new:
        return "", 0
    if not old or not new:
        # 整文件增删只有一个 hunk。无需给十万行建索引，只切分可能进入预览的行。
        text = old or new
        count = _line_count(text)
        span = "1" if count == 1 else f"1,{count}"
        sign, hunk = ("-", f"-{span} +0,0") if old else ("+", f"-0,0 +{span}")
        header = f"--- a/{path}\n+++ b/{path}\n@@ {hunk} @@\n"
        size = len(header) + count + len(text) + (not text.endswith("\n"))
        if limit <= len(header):
            return header[:limit], size
        body = sign + sign.join(normalize_lines(text[:limit]))
        return (header + body)[:limit], size

    kept = []
    size = 0
    for line in difflib.unified_diff(normalize_lines(old), normalize_lines(new), f"a/{path}", f"b/{path}"):
        if size < limit:
            kept.append(line[: limit - size])
        size += len(line)
    return "".join(kept), size


def compute_review_task(rows):
    """构建当前卡片的有界统一差异。"""
    max_diff_chars = 60_000
    diff_text_parts: list[str] = []
    file_summaries: list[str] = []
    original_len = 0
    for row in rows:
        try:
            prefix, size = _review_diff(row, max(0, max_diff_chars - original_len))
        except (OSError, ValueError) as exc:
            logger.warning(f"无法读取 {row['path']} 的审查快照: {exc}")
            continue
        if size:
            original_len += size + (2 if file_summaries else 0)
            file_summaries.append(row["path"])
            if prefix:
                diff_text_parts.append(prefix)

    if not file_summaries:
        return {"kind": "no_diff"}

    combined_diff = "\n\n".join(diff_text_parts)
    truncated = original_len > max_diff_chars
    truncation_note = ""
    if truncated:
        combined_diff = combined_diff[:max_diff_chars] + "\n\n... (diff 已截断，仅展示前 60KB)"
        truncation_note = f"\n\n> ⚠️ 差异已截断（原始 {original_len:,} 字符，仅展示前 {max_diff_chars:,} 字符）"

    files_bullet = "\n".join(f"- `{p}`" for p in file_summaries[:50])
    if len(file_summaries) > 50:
        files_bullet += f"\n... 及其他 {len(file_summaries) - 50} 个文件"

    task_description = (
        "请对以下 `code-reviewer` 任务进行快速代码审查：\n\n"
        "## 范围\n"
        "本轮（user round）涉及以下文件修改：\n"
        f"{files_bullet}\n\n"
        "## 审查重点\n"
        "1. 计划对齐：实现是否符合本轮用户意图？\n"
        "2. 代码质量：命名、错误处理、类型安全、可维护性\n"
        "3. 架构与设计：是否遵循现有架构与 SOLID 原则\n"
        "4. 安全/性能：潜在漏洞、明显的性能问题\n"
        "5. 文档与规范：注释、命名是否符合项目规范\n\n"
        "## 文件差异（unified diff）\n"
        "```diff\n"
        f"{combined_diff}\n"
        "```"
        f"{truncation_note}\n\n"
        "请按 Critical / Important / Suggestions 三档分类输出结论，"
        "并对每条问题给出具体文件:行号与可执行的修复建议。"
    )
    return {
        "kind": "ok",
        "task_description": task_description,
        "file_count": len(file_summaries),
        "truncated": truncated,
        "max_diff_chars": max_diff_chars,
    }
