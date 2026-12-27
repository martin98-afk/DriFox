"""文件更改清单与子代理审查材料。"""

import difflib
from pathlib import Path

from drifox_zero.sdk import normalize_lines, use
from loguru import logger

tools_registry = use("service.tool_runtime:registry")


versions = use("service.foundation:file_operation_recorder")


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

    write_tools = tools_registry().tools_in_group("文件写入")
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
