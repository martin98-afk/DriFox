# -*- coding: utf-8 -*-
"""工具结果截断（S1）— 从 plugins/session_backend/core/context_builder.py 迁出，行为零变化。

迁移动机：context_builder 需 import pipeline，而 pipeline 的 tier 需 import
本模块的 prune_tool_result —— 留在本模块会形成环。迁出后依赖方向为
单向：context_builder → pipeline → tiers → tool_prune。

context_builder 与 message_content 均保留 re-export，既有导入不断。

超过阈值的工具输出，保留头 + 尾，中间用省略标记替换 —— 避免超大
工具结果全量占用上下文 token。阈值随模型上下文容量动态放大。
仅在「组装发送给 LLM 的上下文」时截断，session 原始存储不受影响。

分层截断（避免"截断后 LLM 因信息缺失反复调用工具补查"）：
  A. read 类文件内容：解析 #File: (Lines a-b of N) 元信息，省略标记
     给出被截断区间的文件行号 + read 取回指引（一次精准补查）
  B. 行式条目结果（grep/list/glob）：按行保留头尾条目（保索引），
     省略标记给出条目区间 + 缩小范围重查指引
  C. 通用自由文本：字符 head+tail + 缩小输出范围指引
"""

from __future__ import annotations

import re
from typing import Dict, Optional

from ...dependencies import model_capabilities_api
resolve_context_limit = model_capabilities_api.resolve_context_limit

TOOL_RESULT_MAX_LEN = 8192  # 基础阈值（短上下文模型默认）
TOOL_RESULT_HEAD_KEEP = 4096  # 保留头部字符数
TOOL_RESULT_TAIL_KEEP = 1024  # 保留尾部字符数
TOOL_RESULT_ELLIPSIS = "\n...[工具结果过长，已截断中间 {dropped} 字符，头 {head} + 尾 {tail}]...\n"

def _load_prune_skip() -> frozenset:
    """免截断工具名单：插件配置 ∪ 内置默认（主程序不写死工具名）。

    正式来源有二者取并集：
      ① 工具注册时声明的 metadata["no_prune"]（见 ToolPruneTier._skip）
      ② 系统插件 config_schema 的 prune_skip_tools + 内置默认值
    """
    try:
        from .config import prune_skip_tools

        return prune_skip_tools()
    except Exception:
        return frozenset()


PRUNE_SKIP_TOOLS = _load_prune_skip()

# read 工具输出头: #File: {path} (Lines {a}-{b} of {N})
_FILE_HEADER_RE = re.compile(
    r"^#File: (.+?)(?: \[ref=[^\]]+\])? \(Lines (\d+)-(\d+) of (\d+\+?)\)(?: has_more=(?:false|true next_startline=\d+))?[ \t\r]*$",
    re.MULTILINE,
)

# 行式条目结果标记（grep/list/glob 输出首行）
_LINE_INDEXED_MARKERS = ("匹配文件: ", "目录: ")


def resolve_tool_result_max_len(llm_config: Optional[Dict] = None) -> int:
    """动态工具结果截断阈值：按模型上下文容量缩放。

    - 上下文 <= 32K   -> 8192（基础）
    - 上下文 32K~64K  -> 12288
    - 上下文 64K~128K -> 16384
    - 上下文 >= 128K  -> 24576
    """
    base = TOOL_RESULT_MAX_LEN
    if not llm_config:
        return base
    try:
        context_limit = resolve_context_limit(llm_config)
    except Exception:
        return base
    if context_limit >= 128000:
        return base * 3
    if context_limit >= 64000:
        return base * 2
    if context_limit >= 32000:
        return int(base * 1.5)
    return base


def _is_line_indexed_result(content: str) -> bool:
    """识别行式条目结果（grep/list/glob）：首行带标记，后续按行输出条目。"""
    # 逐行定位，避免 split(maxsplit=4) 为未参与判断的剩余原文分配副本。
    start = 0
    for _ in range(4):
        end = content.find("\n", start)
        line = content[start : end if end >= 0 else None].strip()
        if line.startswith(_LINE_INDEXED_MARKERS) or "个文件:" in line:
            return True
        if end < 0:
            break
        start = end + 1
    return False


def _prune_line_indexed(content: str, head_keep: int, tail_keep: int) -> Optional[str]:
    """行式条目结果按行截断：保留头尾条目，中间按行省略（保索引）。

    返回截断结果；行数不足时返回 None 交给通用截断。
    """
    # 与 split("\n") 一样，末尾换行后的空字符串也占一行。
    total = content.count("\n") + 1
    if total <= 6:
        return None
    avg_line_len = max(1.0, len(content) / total)
    head_lines = max(3, int(head_keep / avg_line_len)) if head_keep else 0
    tail_lines = max(2, int(tail_keep / avg_line_len)) if tail_keep else 0
    if head_lines + tail_lines >= total:
        return None
    # 只找保留部分的边界，省略的数万条匹配不必各自生成字符串。
    left, right = -1, len(content)
    for _ in range(head_lines):
        left = content.index("\n", left + 1)
    for _ in range(tail_lines):
        right = content.rindex("\n", 0, right)
    dropped = total - head_lines - tail_lines
    marker = (
        f"\n...[结果共 {total} 行，已省略中间第 {head_lines + 1}-{total - tail_lines} 行"
        f"（{dropped} 个条目）。如需查看被省略内容，请重新调用工具并缩小范围"
        f"（更精确的 path/pattern/include）]...\n"
    )
    return (content[:left] if head_lines else "") + marker + content[right + 1 :]


def _prune_read_result(content: str, head_keep: int, tail_keep: int) -> Optional[str]:
    """read 类文件内容截断：省略标记给出被截断区间的文件行号 + 取回指引。"""
    m = _FILE_HEADER_RE.match(content)
    if not m:
        return None
    display = m.group(1)
    # 新版 read 头部在路径与 ref 之间附有短指纹；补查必须使用实际文件名。
    if " [ref=" in m.group(0):
        display = re.sub(r"#[0-9a-f]{4}$", "", display)
    start_line, end_line, total_lines = int(m.group(2)), int(m.group(3)), m.group(4)
    dropped = len(content) - head_keep - tail_keep
    if dropped <= 0:
        return content[:head_keep]
    head = content[:head_keep]
    tail = content[-tail_keep:] if tail_keep else ""
    # head 内完整内容行数（去掉 header 行）
    head_content_lines = max(0, head.count("\n") - 1)
    # tail 内行数（从尾部起）
    tail_content_lines = max(0, tail.count("\n"))
    trunc_start = start_line + head_content_lines
    trunc_end = end_line - tail_content_lines
    if trunc_start > trunc_end:
        trunc_start, trunc_end = trunc_end, trunc_start
    marker = (
        f"\n...[已截断中间约 {dropped} 字符（文件第 {trunc_start}-{trunc_end} 行，共 {total_lines} 行）。"
        f"如需查看该区间，可用 read 工具：read {display} startline={trunc_start} endline={trunc_end}]...\n"
    )
    return head + marker + tail


def _prune_generic(content: str, head_keep: int, tail_keep: int) -> str:
    """通用自由文本：字符 head+tail + 缩小输出范围指引。"""
    dropped = len(content) - head_keep - tail_keep
    if dropped <= 0:
        # 阈值配置异常（head+tail >= len），保底只留 head
        return content[:head_keep]
    head = content[:head_keep]
    tail = content[-tail_keep:] if tail_keep else ""
    marker = TOOL_RESULT_ELLIPSIS.format(dropped=dropped, head=head_keep, tail=tail_keep)
    # 追加可操作指引：让 LLM 知道如何取回完整内容，避免盲目重查
    marker += "如需完整内容，可重新调用该工具并缩小输出范围（指定 path/pattern/行号）。"
    return head + marker + tail


def prune_tool_result(
    content: str,
    max_len: Optional[int] = None,
    head_keep: Optional[int] = None,
    tail_keep: Optional[int] = None,
    tool_name: str = "",
    llm_config: Optional[Dict] = None,
) -> str:
    """截断超长工具结果，按结果类型分层保留可操作信息。

    返回截断后的字符串；未超阈值、非字符串或受保护工具原样返回。
    省略标记内含被裁信息，供 token 计量（S2）量化截断收益。
    """
    if not isinstance(content, str) or not content:
        return content
    if tool_name in PRUNE_SKIP_TOOLS:
        return content
    limit = max_len if max_len is not None else resolve_tool_result_max_len(llm_config)
    if len(content) <= limit:
        return content
    # 非正值表示不保留此侧，避免 Python 的 [-0:] 或负长度切片重新附上整段原文。
    head = max(0, head_keep) if head_keep is not None else TOOL_RESULT_HEAD_KEEP
    tail = max(0, tail_keep) if tail_keep is not None else TOOL_RESULT_TAIL_KEEP

    # B: 行式条目结果 → 按行保索引（条目区间 + 重查指引）
    if _is_line_indexed_result(content):
        pruned = _prune_line_indexed(content, head, tail)
        if pruned is not None:
            return pruned
    # A: read 文件结果 → 文件行号区间 + read 取回指引
    pruned = _prune_read_result(content, head, tail)
    if pruned is not None:
        return pruned
    # C: 通用自由文本
    return _prune_generic(content, head, tail)
