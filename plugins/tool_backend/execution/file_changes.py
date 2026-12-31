"""文件更改清单与子代理审查材料。"""

import difflib
from pathlib import Path

from loguru import logger

from ..dependencies import file_operation_recorder as versions
from ..toolkit.registry import ToolRegistry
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


def compute_file_changes(operations: list) -> list:
    """按文件比较首个前置快照与末个后置快照，保留更改栏所需的操作范围。"""

    write_tools = ToolRegistry.get_instance().tools_in_group("文件写入")
    by_path = {}
    for op in operations:
        if op.get("tool_name") in write_tools and op.get("file_path") and op.get("backup_path"):
            by_path.setdefault(op["file_path"], []).append(op)

    rows = []
    for path, ops in by_path.items():
        if all(isinstance(op.get("id"), int) for op in ops):
            ops.sort(key=lambda op: op["id"])
        try:
            old, new = _read_snapshots(ops)
        except OSError, ValueError:
            continue
        if old == new:
            continue
        additions = deletions = 0
        for tag, i, j, k, m in difflib.SequenceMatcher(None, old.splitlines(True), new.splitlines(True)).get_opcodes():
            if tag != "equal":
                deletions += j - i
                additions += m - k
        rows.append({"path": path, "additions": additions, "deletions": deletions, "operations": ops})

    return rows


def compute_review_task(rows):
    """构建当前卡片的有界统一差异。"""
    diff_text_parts: list[str] = []
    file_summaries: list[str] = []

    for row in rows:
        file_key, ops = row["path"], row["operations"]
        if patch := row.get("inline_diff"):
            diff_text_parts.append(patch)
            file_summaries.append(file_key)
            continue
        try:
            old_content, new_content = _read_snapshots(ops)
        except (OSError, ValueError) as exc:
            logger.warning(f"无法读取 {file_key} 的审查快照: {exc}")
            continue

        old_lines = normalize_lines(old_content)
        new_lines = normalize_lines(new_content)
        diff_text = "".join(
            difflib.unified_diff(
                old_lines,
                new_lines,
                fromfile=f"a/{file_key}",
                tofile=f"b/{file_key}",
                lineterm="\n",
            )
        )
        if diff_text:
            diff_text_parts.append(diff_text)
            file_summaries.append(file_key)

    if not diff_text_parts:
        return {"kind": "no_diff"}

    combined_diff = "\n\n".join(diff_text_parts)
    max_diff_chars = 60_000
    truncated = len(combined_diff) > max_diff_chars
    truncation_note = ""
    if truncated:
        original_len = len(combined_diff)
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
